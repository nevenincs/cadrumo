"""IRNR profile completeness gates shared by validation, health, and preflight."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.authority_artifact import ProfileCreateContext
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.calculations.registry.tests.published_authority import published_profile_schema
from ....domain.user_profile.tests.schema_value_support import (
    ACTIVE_NATURAL_PERSON_PLACEHOLDERS,
    NATURAL_PERSON_NAME_PLACEHOLDERS,
)
from ....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    create_user_profile_record,
)
from ..completeness import conditional_profile_missing_required
from ..keys_validation import validate_profile_values
from ..preflight import ProfilePreflightService
from ..validation import ProfileValidationService

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture(autouse=True)
def _governed_facts_in_scope(operation: PinnedAuthorityOperation) -> Iterator[PinnedAuthorityOperation]:
    with validating_governed_facts(operation):
        yield operation


_BASE_VALUES: dict[str, str] = {
    **{path: str(value) for path, value in ACTIVE_NATURAL_PERSON_PLACEHOLDERS.items()},
    "taxpayer_type.entity_type": "natural_person",
    "taxpayer_type.irpf_income_categories": "actividad_economica",
    "identity.tax_id": "X0001500M",
    "tax_residence.jurisdiction_scope": "common_regime",
    "iva.regime": "GENERAL",
    "iva.m303_regime_composition": "general",
    "iva.redeme_enrolled": "false",
    "iva.cash_accounting_regime_enrolled": "false",
    "iva.voluntary_sii_enrolled": "false",
    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
    "censo.large_company": "false",
}


def test_an_unchosen_clave_movil_route_never_makes_a_profile_incomplete(operation: PinnedAuthorityOperation) -> None:
    """An unchosen route resolves to the app request, so it is never owed."""
    taxpayer_model = {
        **{path: str(value) for path, value in ACTIVE_NATURAL_PERSON_PLACEHOLDERS.items()},
        "taxpayer_type.entity_type": "natural_person",
        "taxpayer_type.irpf_income_categories": "actividad_economica",
    }
    unchosen_route = conditional_profile_missing_required(
        {**taxpayer_model, "auth.provider": "clave_movil"}, authority=operation
    )
    configured_qr = conditional_profile_missing_required(
        {**taxpayer_model, "auth.provider": "clave_movil", "auth.clave_movil_route": "qr"},
        authority=operation,
    )
    certificate = conditional_profile_missing_required(
        {**taxpayer_model, "auth.provider": "certificate"}, authority=operation
    )

    assert unchosen_route == ()
    assert configured_qr == ()
    assert certificate == ()


def test_profile_key_validation_applies_irnr_conditional_requirements(
    operation: PinnedAuthorityOperation,
) -> None:
    cases = (
        (
            "missing-country",
            {"taxpayer_type.fiscal_residency": "non_resident_irnr"},
            False,
            ("taxpayer_type.country_of_fiscal_residence",),
        ),
        (
            "gb-missing-representante",
            {
                "taxpayer_type.fiscal_residency": "non_resident_irnr",
                "taxpayer_type.country_of_fiscal_residence": "GB",
            },
            False,
            ("taxpayer_type.representante_fiscal_nif", "taxpayer_type.representante_fiscal_nombre"),
        ),
        (
            "eu-country",
            {
                "taxpayer_type.fiscal_residency": "non_resident_irnr",
                "taxpayer_type.country_of_fiscal_residence": "FR",
            },
            True,
            (),
        ),
    )

    for case_id, overrides, expected_valid, expected_missing in cases:
        result = validate_profile_values({**_BASE_VALUES, **overrides}, operation=operation)

        assert result.valid is expected_valid, case_id
        for missing_path in expected_missing:
            assert missing_path in result.missing_required, case_id


def test_lifecycle_validation_reports_conditional_irnr_profile_errors() -> None:
    schema = published_profile_schema()
    facts = (
        UserProfileFact(path="identity.tax_id", value="B00015032"),
        UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
        UserProfileFact(path="iva.regime", value="GENERAL"),
        UserProfileFact(path="iva.m303_regime_composition", value="general"),
        UserProfileFact(path="iva.redeme_enrolled", value=False),
        UserProfileFact(path="iva.cash_accounting_regime_enrolled", value=False),
        UserProfileFact(path="iva.voluntary_sii_enrolled", value=False),
        UserProfileFact(path="iva.hydrocarbon_deposit_advance_payment_deduction_entitled", value=False),
        UserProfileFact(path="taxpayer_type.entity_type", value="legal_entity"),
        UserProfileFact(path="taxpayer_type.fiscal_residency", value="non_resident_irnr"),
        UserProfileFact(path="taxpayer_type.country_of_fiscal_residence", value="GB"),
    )

    report = ProfileValidationService(schema=schema, authority=pinned_operation_for_tests()).validate_facts(
        "77777777-7777-4777-8777-777777777777", facts
    )

    error_paths = {issue.path for issue in report.issues if issue.severity.value == "error"}
    assert "taxpayer_type.representante_fiscal_nif" in error_paths
    assert "taxpayer_type.representante_fiscal_nombre" in error_paths


def test_profile_key_validation_does_not_require_iva_regime_for_natural_person_without_activity(
    operation: PinnedAuthorityOperation,
) -> None:
    result = validate_profile_values(
        {
            **{path: str(value) for path, value in NATURAL_PERSON_NAME_PLACEHOLDERS.items()},
            "identity.tax_id": "12345678Z",
            "tax_residence.jurisdiction_scope": "common_regime",
            "taxpayer_type.entity_type": "natural_person",
            "taxpayer_type.irpf_income_categories": "capital_inmobiliario",
        },
        operation=operation,
    )

    assert result.valid is True
    assert "iva.regime" not in result.missing_required


def test_lifecycle_validation_allows_natural_person_without_activity_to_omit_iva_regime() -> None:
    schema = published_profile_schema()
    facts = (
        UserProfileFact(path="identity.tax_id", value="12345678Z"),
        UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
        UserProfileFact(path="taxpayer_type.entity_type", value="natural_person"),
        UserProfileFact(path="taxpayer_type.irpf_income_categories", value="capital_inmobiliario"),
    )

    report = ProfileValidationService(schema=schema, authority=pinned_operation_for_tests()).validate_facts(
        "77777777-7777-4777-8777-777777777777", facts
    )

    error_paths = {issue.path for issue in report.issues if issue.severity.value == "error"}
    assert "iva.regime" not in error_paths


def test_lifecycle_validation_requires_natural_person_with_activity_to_declare_iva_regime() -> None:
    schema = published_profile_schema()
    facts = (
        UserProfileFact(path="identity.tax_id", value="12345678Z"),
        UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
        UserProfileFact(path="taxpayer_type.entity_type", value="natural_person"),
        UserProfileFact(path="taxpayer_type.irpf_income_categories", value="actividad_economica"),
    )

    report = ProfileValidationService(schema=schema, authority=pinned_operation_for_tests()).validate_facts(
        "77777777-7777-4777-8777-777777777777", facts
    )

    error_paths = {issue.path for issue in report.issues if issue.severity.value == "error"}
    assert "iva.regime" in error_paths


def test_profile_preflight_reports_irnr_country_as_missing_before_modelo_work(
    operation: PinnedAuthorityOperation,
) -> None:
    schema = published_profile_schema()
    record = create_user_profile_record(
        context=ProfileCreateContext(schema=schema, generation=operation.generation),
        setup_state=ProfileSetupState.COMPLETE,
        profile_id="88888888-8888-4888-8888-888888888888",
        facts=(
            UserProfileFact(path="identity.tax_id", value="X0001500M"),
            UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
            UserProfileFact(path="iva.regime", value="GENERAL"),
            UserProfileFact(path="iva.m303_regime_composition", value="general"),
            UserProfileFact(path="iva.redeme_enrolled", value=False),
            UserProfileFact(path="iva.cash_accounting_regime_enrolled", value=False),
            UserProfileFact(path="iva.voluntary_sii_enrolled", value=False),
            UserProfileFact(path="iva.hydrocarbon_deposit_advance_payment_deduction_entitled", value=False),
            UserProfileFact(path="taxpayer_type.fiscal_residency", value="non_resident_irnr"),
        ),
    )

    report = ProfilePreflightService(schema=schema).report(
        record=record,
        modelo="210",
        revision_id="2025",
        period=Period.from_year_and_code(2026, "1T"),
    )

    missing_paths = {f"{item.section_key}.{item.field_key}" for item in report.missing}
    assert report.ready is False
    assert "taxpayer_type.country_of_fiscal_residence" in missing_paths
