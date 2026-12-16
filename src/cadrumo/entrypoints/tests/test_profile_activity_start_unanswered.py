"""A profile carrying on an activity without its alta date is told so, and keeps working.

Unanswered, the start date holds back no period, so every period of the
support envelope is listed as owed. The profile still loads and lists its
declarations; the list says why earlier periods are there, the overview names
the date as missing, and stating it ends both.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.storage.tests.profile_capsule_runtime import bound_test_profile_record
from ...application.user_profile.fact_write import ProfileFactWriteDoor, apply_profile_fact_changes
from ...application.user_profile.view_operation import ProfileViewMissingItem
from ...domain.buckets.event import BucketEventType
from ...domain.calculations.registry.authority import bundled_indexed_authority
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.tests.tax_id_fixture import runtime_nif_check_letter
from ...domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from ...domain.user_profile.values import ProfileSetupState, UserProfileFact
from ..workbench_generation_composition import compose_secure_declaration_list_reader
from .profile_view_support import overview_items, registered_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_START = "censo.activity_start_date"
_NIF_NUMBER = 34567890


def test_a_profile_without_its_alta_loads_lists_says_why_and_names_the_date(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        nif = f"{_NIF_NUMBER:08d}{runtime_nif_check_letter(_NIF_NUMBER, authority=operation)}"
    facts = {path: value for path, value in REQUIRED_PROFILE_PLACEHOLDERS.items() if value is not None and value != ""}
    with registered_profile(tmp_path, {**facts, "identity.tax_id": nif}) as (profile_id, operation):
        with bound_test_profile_record(profile_id) as repository:
            current = repository.load(profile_id)
            completed = repository.complete_setup(
                profile_id,
                expected_revision=current.record_revision,
                expected_content_digest=current.content_digest,
                authority=pinned_operation_for_tests(),
            )
            # Stored before the date was owed.
            stored = repository.apply_fact_changes(
                profile_id,
                facts=tuple(fact for fact in completed.facts if fact.path != _START),
                expected_revision=completed.record_revision,
                expected_content_digest=completed.content_digest,
                event_type=BucketEventType.PROFILE_VALUES_UPDATED,
                event_payload={"changed_fact_count": "1", "door": ProfileFactWriteDoor.MANAGER_FIELD.value},
            )
        assert stored.setup_state is ProfileSetupState.COMPLETE

        def listed() -> bool:
            return compose_secure_declaration_list_reader(
                profile_id=str(profile_id), operation=operation, capture_memory=None
            )().activity_start_unanswered

        def missing() -> list[str]:
            return [
                item.path for item in overview_items(profile_id, operation) if isinstance(item, ProfileViewMissingItem)
            ]

        assert listed() is True
        assert _START in missing()

        apply_profile_fact_changes(
            profile_id=str(profile_id),
            changes=(UserProfileFact(path=_START, value=REQUIRED_PROFILE_PLACEHOLDERS[_START]),),
            door=ProfileFactWriteDoor.MANAGER_FIELD,
            expected_record=stored,
            profile_decode_context=operation.profile_decode_context(),
            authority=pinned_operation_for_tests(),
        )
        assert listed() is False
        assert _START not in missing()
