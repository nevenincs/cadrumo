"""Tests for the centralized strict user-profile schema."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ....core.classification.policies import SensitivityClass
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.ccaa_catalogue import ccaa_choices
from ...calculations.registry.tests.published_authority import (
    published_legal_evidence_text,
    published_legal_references,
    published_profile_schema,
)
from ..schema import (
    ProfileFieldDefinition,
    ProfileFieldType,
    ProfileRemovePolicy,
    ProfileSchemaDefinition,
    ProfileSectionDefinition,
    ProfileSnapshotPolicy,
    enum_value_refusal,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_committed_user_profile_schema_loads_with_canonical_sections() -> None:
    schema = published_profile_schema()

    assert schema.id == "cadrumo.user_profile"
    assert schema.version == 16
    assert schema.snapshot_policy is ProfileSnapshotPolicy.IMMUTABLE_SECURE_SNAPSHOT_HASH
    assert schema.remove_policy is ProfileRemovePolicy.LIVE_PROFILE_TOMBSTONE_RETAIN_SNAPSHOTS
    assert {
        "identity",
        "tax_residence",
        "censo",
        "attribution_entity_socios",
        "activities",
        "irpf",
        "withholding",
        "iva",
        "renta_filing",
        "renta_inmueble",
        "renta_arrendamiento",
        "inversiones_posicion",
        "renta_taxpayer",
        "renta_spouse",
        "renta_family",
        "provenance",
    } <= {section.key for section in schema.sections}


def test_committed_user_profile_schema_exposes_profile_lookup_metadata() -> None:
    schema = published_profile_schema()

    tax_id = schema.field("identity.tax_id")
    assert tax_id.type is ProfileFieldType.STRING
    assert tax_id.required is True
    assert tax_id.sensitivity is SensitivityClass.IDENTITY
    assert "tax.id" in tax_id.model_selectors

    large_company = schema.field("censo.large_company")
    assert large_company.type is ProfileFieldType.BOOLEAN
    assert "enrollment.large_company" in large_company.schedule_predicates
    assert set(large_company.legal_refs) == {"ley-37-1992:art-121", "rd-1624-1992:art-71"}
    assert "6.010.121,04" in large_company.description

    public_admin_budget = schema.field("censo.public_administration_budget_gt_6000000")
    assert public_admin_budget.type is ProfileFieldType.BOOLEAN
    assert "enrollment.public_administration_budget_gt_6000000" in public_admin_budget.schedule_predicates
    assert set(public_admin_budget.legal_refs) == {"orden-eha-586-2011:art-1", "rd-439-2007:art-108"}
    assert "6 million" in public_admin_budget.description

    autoconsumo_promotor_base = schema.field("iva.autoconsumo_promotor_base")
    assert autoconsumo_promotor_base.type is ProfileFieldType.MONEY
    assert autoconsumo_promotor_base.sensitivity is SensitivityClass.FINANCIAL

    ccaa = schema.field("tax_residence.ccaa")
    assert ccaa.type is ProfileFieldType.ENUM
    assert "cataluna" in ccaa.enum_values

    marital_status = schema.field("renta_taxpayer.marital_status")
    assert marital_status.type is ProfileFieldType.ENUM
    assert marital_status.enum_values == ("1", "2", "3", "4", "5")

    situacion = schema.field("renta_family.situacion_familiar")
    assert situacion.type is ProfileFieldType.ENUM
    assert "soltero" in situacion.enum_values


@pytest.mark.usefixtures("operation")
def test_the_residence_field_admits_every_territory_the_catalogue_declares(operation: PinnedAuthorityOperation) -> None:
    """The write door accepts a ciudad autónoma, as LIRPF DA 32 requires.

    Before this, a resident of Ceuta or Melilla could not record their residence:
    the enum declaration omitted both tokens, so ``enum_value_refusal`` refused
    the only answer they could give. The admitted set is read off the residence
    catalogue, so the two declarations cannot drift apart.
    """
    field = published_profile_schema().field("tax_residence.ccaa")

    assert field.enum_values == tuple(str(token) for token in ccaa_choices(authority=operation))
    for token in ("ceuta", "melilla"):
        assert enum_value_refusal(field, token) is None
    assert enum_value_refusal(field, "navarra") is not None


def test_image_reading_capability_leaves_the_off_host_decision_to_the_cloud_gate() -> None:
    """``llm_vision`` permits a read; it does not promise where the read runs.

    The selected lane decides whether a read leaves the computer, and an
    off-host read is gated by ``cloud_evidence_upload`` and per-read consent. A
    description that promised on-host reading would tell the person the
    document stays here whichever model they selected.
    """
    description = published_profile_schema().field("capabilities.llm_vision").description

    assert "cloud_evidence_upload" in description
    for promise in ("on-host", "no byte leaves", "local vision"):
        assert promise not in description


def test_committed_user_profile_schema_legal_refs_resolve_against_catalogue_and_corpus() -> None:
    schema = published_profile_schema()
    refs_by_field = {
        f"{section.key}.{field.key}": field.legal_refs
        for section in schema.sections
        for field in section.fields
        if field.legal_refs
    }
    refs = sorted({ref for field_refs in refs_by_field.values() for ref in field_refs})

    assert refs_by_field, "committed user-profile schema carries no field legal_refs"
    resolved = published_legal_references(refs)
    missing = sorted(ref for ref in refs if ref not in resolved)
    assert not missing, f"user-profile schema legal_refs absent from registry legal catalogue: {missing}"
    for ref in refs:
        assert published_legal_evidence_text(ref).strip(), f"published legal evidence is empty for {ref!r}"
        assert resolved[ref].corpus_ref, f"published legal reference {ref!r} has no corpus anchor"


def test_user_profile_schema_models_are_strict_frozen_and_forbid_extras() -> None:
    field = ProfileFieldDefinition.model_validate(
        {
            "key": "tax_id",
            "type": "string",
            "sensitivity": "identity",
            "description": "Tax identifier.",
        },
    )

    assert field.type is ProfileFieldType.STRING
    assert field.sensitivity is SensitivityClass.IDENTITY

    with pytest.raises(ValidationError, match="frozen_instance"):
        field.required = True

    with pytest.raises(ValidationError, match="extra_forbidden"):
        ProfileFieldDefinition.model_validate(
            {
                "key": "tax_id",
                "type": "string",
                "sensitivity": "identity",
                "description": "Tax identifier.",
                "unexpected": "not allowed",
            },
        )

    with pytest.raises(ValidationError, match="extra_forbidden"):
        ProfileFieldDefinition.model_validate(
            {
                "key": "tax_id",
                "type": "string",
                "sensitivity": "identity",
                "description": "Tax identifier.",
                "export_headers": ["profile_tax_id"],
            },
        )


def test_enum_fields_require_declared_values() -> None:
    with pytest.raises(ValidationError, match="enum fields must declare enum_values"):
        ProfileFieldDefinition.model_validate(
            {
                "key": "ccaa",
                "type": "enum",
                "sensitivity": "identity",
                "description": "Tax residence.",
            },
        )


def test_model_selector_resolves_to_the_declaring_field_path() -> None:
    schema = published_profile_schema()

    resolved = schema.path_for_model_selector("has_employees")

    assert resolved == "withholding.has_employees"
    assert "has_employees" in schema.field(resolved).model_selectors


def test_a_schema_that_answered_a_selector_still_equals_one_that_did_not() -> None:
    # Decode contexts compare their schemas, so what a schema has worked out is no part of its value.
    schema = published_profile_schema()
    fresh = ProfileSchemaDefinition.model_validate(schema.model_dump())
    asked = ProfileSchemaDefinition.model_validate(schema.model_dump())

    assert asked.path_for_model_selector("has_employees") == "withholding.has_employees"

    assert asked == fresh
    assert fresh == asked


def test_every_committed_model_selector_either_resolves_or_is_declared_twice() -> None:
    """No committed selector may resolve to a field that does not declare it.

    Guards the resolver against the failure that would matter in production:
    returning a confidently wrong path. A token declared by two fields is
    permitted to resolve to nothing, but a token that resolves at all must
    resolve to a field carrying that exact token.
    """
    schema = published_profile_schema()
    declared = {
        selector for section in schema.sections for field in section.fields for selector in field.model_selectors
    }
    assert declared, "the committed schema declares no model selectors at all"

    for selector in sorted(declared):
        resolved = schema.path_for_model_selector(selector)
        if resolved is None:
            continue
        assert selector in schema.field(resolved).model_selectors


def test_unknown_and_blank_model_selectors_resolve_to_nothing() -> None:
    schema = published_profile_schema()

    assert schema.path_for_model_selector("no_such_selector_token") is None
    assert schema.path_for_model_selector("") is None
    assert schema.path_for_model_selector("   ") is None


def test_ambiguous_model_selector_resolves_to_nothing_rather_than_guessing() -> None:
    """A token two fields declare has no single correct path, so none is returned.

    The committed schema happens to declare each token once, so the ambiguity
    this guards against cannot be reproduced from real data and is constructed
    here instead. Returning either candidate would mislabel the other.
    """
    schema = published_profile_schema()
    shared_selector = "shared_ambiguous_selector"
    section = ProfileSectionDefinition.model_validate(
        {
            "key": "ambiguity_probe",
            "title": "Ambiguity probe",
            "sensitivity": "identity",
            "fields": (
                {
                    "key": "first_declaring_field",
                    "type": "string",
                    "sensitivity": "identity",
                    "description": "First field declaring the shared selector.",
                    "model_selectors": (shared_selector,),
                },
                {
                    "key": "second_declaring_field",
                    "type": "string",
                    "sensitivity": "identity",
                    "description": "Second field declaring the shared selector.",
                    "model_selectors": (shared_selector,),
                },
            ),
        },
    )
    ambiguous = ProfileSchemaDefinition.model_validate(
        {
            "id": schema.id,
            "version": schema.version,
            "title": schema.title,
            "snapshot_policy": schema.snapshot_policy.value,
            "remove_policy": schema.remove_policy.value,
            "sections": (*schema.sections, section),
        },
    )

    assert ambiguous.path_for_model_selector(shared_selector) is None
    # The same schema still resolves an unambiguous token, so the None above is
    # the ambiguity refusal and not a resolver broken by the added section.
    assert ambiguous.path_for_model_selector("has_employees") == "withholding.has_employees"


def test_schema_rejects_duplicate_section_keys() -> None:
    schema = published_profile_schema()
    duplicate = schema.sections[0]

    with pytest.raises(ValidationError, match="duplicate section keys"):
        ProfileSchemaDefinition.model_validate(
            {
                "id": schema.id,
                "version": schema.version,
                "title": schema.title,
                "snapshot_policy": schema.snapshot_policy.value,
                "remove_policy": schema.remove_policy.value,
                "sections": (*schema.sections, duplicate),
            },
        )


def test_a_copy_given_other_sections_resolves_selectors_from_its_own_sections() -> None:
    schema = published_profile_schema()
    assert schema.path_for_model_selector("has_employees") == "withholding.has_employees"

    without = schema.model_copy(
        update={"sections": tuple(section for section in schema.sections if section.key != "withholding")}
    )

    assert without.path_for_model_selector("has_employees") is None
    assert schema.path_for_model_selector("has_employees") == "withholding.has_employees"
