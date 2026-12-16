"""Encrypted profile persistence proof that the profile holds one Cl@ve identity.

The application auth tests own the identity comparison policy. This test owns
the separate persistence fact: the identity Cl@ve signs in with is the stored
``identity.tax_id``, and the validated edit door refuses a second copy apart
from it, so no divergent identity can be persisted.
"""

from __future__ import annotations

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
    seed_test_profile_record,
)
from cadrumo.adapters.persistence.storage.tests.profile_storage_root_fixture import bucket_session_storage_fixture
from cadrumo.application.user_profile.fact_write import ProfileFactWriteDoor, apply_profile_fact_changes
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.domain.user_profile.errors import ProfileSchemaValidationError
from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record

from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "5a5a5a5a-5a5a-4a5a-8a5a-5a5a5a5a5a5a"
_PROFILE_LABEL = "divergence-operator"
_TAX_ID = "12345678Z"
_OTHER_TAX_ID = "00001005Q"
_TAX_ID_PATH = "identity.tax_id"
_DNI_NIE_PATH = "auth.dni_nie"

_isolated_backend = bucket_session_storage_fixture(_BUCKET_ID)


def _register_with_tax_id() -> None:
    """Publish the capsule carrying a fiscal id before reading the bucket."""
    seed_test_profile_record(
        create_user_profile_record(
            setup_state=ProfileSetupState.COMPLETE,
            profile_id=_BUCKET_ID,
            facts=(
                UserProfileFact(path=_TAX_ID_PATH, value=_TAX_ID),
                UserProfileFact(path="auth.clave_movil_route", value="qr"),
            ),
            context=profile_creation_context_for_test(),
        ),
        label=_PROFILE_LABEL,
    )


def _write_dni_nie(value: str, *, authority: GovernedFactSource) -> None:
    """Try to set the retired ``auth.dni_nie`` through the validated edit door."""
    with bound_test_profile_record(_BUCKET_ID) as repository:
        apply_profile_fact_changes(
            profile_id=_BUCKET_ID,
            changes=(UserProfileFact(path=_DNI_NIE_PATH, value=value),),
            door=ProfileFactWriteDoor.MANAGER_FIELD,
            profile_decode_context=repository.session.profile_decode_context,
            authority=authority,
        )


def _stored() -> dict[str, str | None]:
    with bound_test_profile_record(_BUCKET_ID) as repository:
        values = record_to_path_values(repository.load(_BUCKET_ID))
    return {path: values.get(path) for path in (_TAX_ID_PATH, _DNI_NIE_PATH)}


def test_the_validated_edit_door_refuses_a_second_clave_identity() -> None:
    """A copy of the identity apart from the tax identifier is not a profile fact."""
    _register_with_tax_id()
    with pytest.raises(ProfileSchemaValidationError, match=r"auth\.dni_nie"):
        _write_dni_nie(_OTHER_TAX_ID, authority=pinned_operation_for_tests())

    assert _stored() == {_TAX_ID_PATH: _TAX_ID, _DNI_NIE_PATH: None}
