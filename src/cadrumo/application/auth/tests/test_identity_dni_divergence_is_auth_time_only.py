"""Application-owned identity comparison policy.

The profile-persistence proof that a divergent pair can be written and read
back lives with the encrypted persistence adapter tests. These tests keep the
auth-time policy inward and feed it the application-owned credential value it
would receive after profile resolution.
"""

from __future__ import annotations

import pytest

from ....core.auth_provider import AuthProviderKind
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ..sessions import (
    AuthProfileIdentityMismatchError,
    ClaveCredentials,
    assert_active_profile_identity_matches_provider,
)
from .leased_profile_authority import leased_profile_decode_context

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_TAX_ID = "12345678Z"
_OTHER_TAX_ID = "00001005Q"


def _credentials(kind: AuthProviderKind, *, dni_nie: str) -> ClaveCredentials:
    """Build the application credential value handed to the auth-time guard."""
    return ClaveCredentials(
        provider_kind=kind,
        dni_nie=dni_nie,
        profile_tax_id=_TAX_ID,
    )


@pytest.mark.parametrize("kind", [AuthProviderKind.CLAVE_MOVIL, AuthProviderKind.CLAVE_PERMANENTE])
def test_live_authentication_is_where_the_divergence_is_refused(
    kind: AuthProviderKind, operation: PinnedAuthorityOperation
) -> None:
    """The auth-time guard refuses a credential for another taxpayer."""
    with pytest.raises(AuthProfileIdentityMismatchError) as raised:
        assert_active_profile_identity_matches_provider(
            _credentials(kind, dni_nie=_OTHER_TAX_ID),
            profile_decode_context=leased_profile_decode_context(),
            authority=operation,
        )
    assert raised.value.translated_message == "application.auth.sessions.errors.clave_identity_profile_mismatch"


@pytest.mark.parametrize("kind", [AuthProviderKind.CLAVE_MOVIL, AuthProviderKind.CLAVE_PERMANENTE])
def test_the_matching_profile_still_authenticates(kind: AuthProviderKind, operation: PinnedAuthorityOperation) -> None:
    """The positive control proves the guard does not refuse every profile."""
    expected_identity = assert_active_profile_identity_matches_provider(
        _credentials(kind, dni_nie=_TAX_ID), profile_decode_context=leased_profile_decode_context(), authority=operation
    )
    assert expected_identity == _TAX_ID
