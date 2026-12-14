"""Application auth-probe policy tests for an unbound session.

The probe and scope capabilities remain inward fakes because these cases
exercise the application answer for an unbound session.
"""

from __future__ import annotations

import pytest

from cadrumo.application.auth.operator_probes import (
    active_profile_path_values,
    live_auth_identity_state,
    probe_clave_credentials,
)
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.config import override_settings
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ...tests.operator_probe_fakes import fake_operator_probe_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_LOCKED_OPERATOR_PROBE_PORTS = fake_operator_probe_ports(active_profile_session_bound=False)


def test_the_profile_read_is_declined_when_no_session_is_bound(operation: PinnedAuthorityOperation) -> None:
    """The guarantee itself: no session means no read is attempted."""

    assert active_profile_path_values(operator_probe_ports=_LOCKED_OPERATOR_PROBE_PORTS, operation=operation) == {}


def test_the_credential_probe_reports_nothing_from_an_unread_profile(operation: PinnedAuthorityOperation) -> None:
    """A locked workstation reports no profile-borne credential."""

    with override_settings(cadrumo_clave_movil_dni_nie=None) as settings:
        credentials = probe_clave_credentials(
            AuthProviderKind.CLAVE_MOVIL,
            settings=settings,
            operator_probe_ports=_LOCKED_OPERATOR_PROBE_PORTS,
            operation=operation,
        )

    assert credentials is not None
    assert credentials.dni_nie == ""


def test_the_identity_state_probe_answers_without_a_session(operation: PinnedAuthorityOperation) -> None:
    """The alignment ladder reports a state rather than refusing."""

    with override_settings(cadrumo_clave_movil_dni_nie=None) as settings:
        profile_present, provider_present, alignment = live_auth_identity_state(
            AuthProviderKind.CLAVE_MOVIL,
            settings=settings,
            operator_probe_ports=_LOCKED_OPERATOR_PROBE_PORTS,
            operation=operation,
        )

    assert profile_present is False
    assert provider_present is False
    assert alignment
