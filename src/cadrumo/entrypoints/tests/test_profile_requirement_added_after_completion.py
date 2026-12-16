"""A profile stored complete before a detail became required keeps working.

A requirement the product adds later (here the IRPF estimation method of a
natural person with economic activity) is a completeness gap: the profile
still loads, its declarations are still listed, and the overview names the
detail as missing. Saving an unrelated field still works; only a change that
itself empties a required detail is refused.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.storage.tests.profile_capsule_runtime import bound_test_profile_record
from ...application.user_profile.fact_write import ProfileFactWriteDoor, apply_profile_fact_changes
from ...application.user_profile.view_operation import ProfileViewMissingItem
from ...domain.buckets.event import BucketEventType
from ...domain.calculations.registry.authority import bundled_indexed_authority
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.tests.tax_id_fixture import runtime_nif_check_letter
from ...domain.user_profile.errors import ProfileSchemaValidationError
from ...domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from ...domain.user_profile.values import ProfileSetupState, UserProfileFact
from ..workbench_generation_composition import compose_secure_declaration_list_reader
from .profile_view_support import overview_items, registered_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_REGIME = "irpf.estimation_regime"
_NIF_NUMBER = 23456789


def test_a_completed_profile_missing_a_later_requirement_loads_lists_and_names_it(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        nif = f"{_NIF_NUMBER:08d}{runtime_nif_check_letter(_NIF_NUMBER, authority=operation)}"
    facts = {path: value for path, value in REQUIRED_PROFILE_PLACEHOLDERS.items() if value is not None and value != ""}
    assert facts["taxpayer_type.irpf_income_categories"] == "actividad_economica"
    with registered_profile(tmp_path, {**facts, "identity.tax_id": nif}) as (profile_id, operation):
        with bound_test_profile_record(profile_id) as repository:
            current = repository.load(profile_id)
            completed = repository.complete_setup(
                profile_id,
                expected_revision=current.record_revision,
                expected_content_digest=current.content_digest,
                authority=pinned_operation_for_tests(),
            )
            # The record as it was stored before the method was required.
            stored = repository.apply_fact_changes(
                profile_id,
                facts=tuple(fact for fact in completed.facts if fact.path != _REGIME),
                expected_revision=completed.record_revision,
                expected_content_digest=completed.content_digest,
                event_type=BucketEventType.PROFILE_VALUES_UPDATED,
                event_payload={"changed_fact_count": "1", "door": ProfileFactWriteDoor.MANAGER_FIELD.value},
            )
        assert stored.setup_state is ProfileSetupState.COMPLETE

        # It loads, and the overview names the missing method with its field.
        missing = [
            item.path for item in overview_items(profile_id, operation) if isinstance(item, ProfileViewMissingItem)
        ]
        assert _REGIME in missing

        # Its declarations are listed.
        inputs = compose_secure_declaration_list_reader(
            profile_id=str(profile_id), operation=operation, capture_memory=None
        )()
        assert inputs is not None

        decode = operation.profile_decode_context()
        # An unrelated edit is saved, the standing gap notwithstanding.
        renamed = apply_profile_fact_changes(
            profile_id=str(profile_id),
            changes=(UserProfileFact(path="identity.name", value="Renamed"),),
            door=ProfileFactWriteDoor.MANAGER_FIELD,
            expected_record=stored,
            profile_decode_context=decode,
            authority=pinned_operation_for_tests(),
        )
        assert renamed.record_revision > stored.record_revision

        # A change that opens a gap of its own is still refused.
        with pytest.raises(ProfileSchemaValidationError):
            apply_profile_fact_changes(
                profile_id=str(profile_id),
                changes=(UserProfileFact(path="iva.redeme_enrolled", value=None),),
                door=ProfileFactWriteDoor.MANAGER_FIELD,
                expected_record=renamed,
                profile_decode_context=decode,
                authority=pinned_operation_for_tests(),
            )

        # Stating the method closes the gap.
        stated = apply_profile_fact_changes(
            profile_id=str(profile_id),
            changes=(UserProfileFact(path=_REGIME, value="directa_normal"),),
            door=ProfileFactWriteDoor.MANAGER_FIELD,
            expected_record=renamed,
            profile_decode_context=decode,
            authority=pinned_operation_for_tests(),
        )
        missing = [
            item.path for item in overview_items(profile_id, operation) if isinstance(item, ProfileViewMissingItem)
        ]
        assert _REGIME not in missing
        assert UUID(str(stated.profile_id)) == profile_id
