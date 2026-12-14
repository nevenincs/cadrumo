"""Option B explicit-authority contracts for application user-profile services."""

from __future__ import annotations

import pytest

from ....core.errors.hierarchy import InternalInvariantError
from ....core.hashing import content_hash_hex
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.authority_artifact import AuthorityGenerationPin, ProfileCreateContext
from ....domain.calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ..capsule_record import ProfileRecordSession
from ..completeness import (
    IVA_REGIME_PATH,
    conditional_profile_missing_required,
    iva_regime_required,
    missing_required_field_paths,
    profile_completeness_gaps,
    schema_requirement_applies,
)
from ..fact_write import judge_profile_fact_changes
from ..filing_baseline import missing_filing_baseline_flag_groups
from ..validation import ProfileValidationService, reject_invalid_profile_facts

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE_UUID = "99999999-9999-4999-8999-999999999998"


def _create_context(operation: PinnedAuthorityOperation) -> ProfileCreateContext:
    pin = AuthorityGenerationPin(
        content_hash_hex({"generation": "option-b-user-profile-app"}),
        content_hash_hex({"reader": "option-b-user-profile-app"}),
    )
    return ProfileCreateContext(schema=operation.profile_schema(), generation=pin)


def test_completeness_and_filing_baseline_work_with_explicit_authority_outside_scope(
    operation: PinnedAuthorityOperation,
) -> None:
    """Completeness and filing-baseline APIs run explicitly with zero ambient scope."""
    schema = operation.profile_schema()
    values = {
        "taxpayer_type.entity_type": "natural_person",
        "taxpayer_type.irpf_income_categories": "actividad_economica",
        "identity.tax_id": "12345678Z",
        "iva.regime": "GENERAL",
    }
    with outside_governed_fact_validation():
        assert iva_regime_required(values, authority=operation) is True
        assert schema_requirement_applies(IVA_REGIME_PATH, values, authority=operation) is True
        missing = missing_required_field_paths(schema, values, authority=operation)
        assert isinstance(missing, tuple)
        cond_missing = conditional_profile_missing_required(values, authority=operation)
        assert "censo.large_company" in cond_missing
        gaps = profile_completeness_gaps(schema, values, authority=operation)
        assert "censo.large_company" in gaps.conditional

        identity_missing, cond_flags = missing_filing_baseline_flag_groups(
            {"taxpayer_type.entity_type": "legal_entity", "identity.tax_id": "B00015016"},
            profile_path_flags={
                "identity.legal_entity_form": "legal-entity-form",
                "identity.legal_name": "legal-name",
            },
            authority=operation,
        )
        assert identity_missing == ("legal-entity-form", "legal-name")
        assert isinstance(cond_flags, tuple)


def test_validation_and_fact_write_judging_work_outside_ambient_scope(
    operation: PinnedAuthorityOperation,
) -> None:
    """Validation and fact-write judgement accept explicit authority outside ambient scope."""
    create_ctx = _create_context(operation)
    schema = operation.profile_schema()
    with outside_governed_fact_validation():
        record = create_user_profile_record(
            setup_state=ProfileSetupState.INCOMPLETE,
            profile_id=_PROFILE_UUID,
            facts=(UserProfileFact(path="identity.tax_id", value="12345678Z"),),
            context=create_ctx,
            authority=operation,
        )
        # Ambient ValidationService refuses outside scope when no explicit authority is supplied.
        with pytest.raises(InternalInvariantError):
            ProfileValidationService(schema=schema).validate_record(record)

        report = ProfileValidationService(schema=schema, authority=operation).validate_record(record)
        assert report.issues

        reject_invalid_profile_facts(
            _PROFILE_UUID,
            (UserProfileFact(path="identity.tax_id", value="12345678Z"),),
            require_complete=False,
            schema=schema,
            authority=operation,
        )

        judgement = judge_profile_fact_changes(
            profile_id=_PROFILE_UUID,
            current=record,
            changes=(UserProfileFact(path="identity.name", value="Ada"),),
            schema=schema,
            authority=operation,
        )
        assert any(f.path == "identity.name" and f.value == "Ada" for f in judgement.facts)


def test_capsule_record_session_carries_explicit_authority() -> None:
    """ProfileRecordSession keeps its bound explicit authority reference."""
    assert "authority" in ProfileRecordSession.__dataclass_fields__
