from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from cadrumo.application.tests.operator_scope_fakes import build_inward_operator_scope_ports_for_active_route

from ....core.auth_provider import AuthProviderKind
from ....core.config import override_settings
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....tests.certificates import CERTIFICATE_BUNDLE_INPUT, build_pkcs12_bundle
from ...live.tests.unopened_live_ports import unopened_browser_session_factory
from ...tests.operator_probe_fakes import fake_operator_probe_ports
from ..credentials import active_auth_projection_span
from ..operator import login_operator_auth
from ..operator_results import AuthConfigureNoActiveBucketError
from .certificate_secret_fakes import InMemoryCertificateSecretBackendFactory

_OPERATOR_SCOPE_PORTS = build_inward_operator_scope_ports_for_active_route()

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
_OPERATOR_PROBE_PORTS = fake_operator_probe_ports(active_profile_session_bound=False)
_CERTIFICATE_SECRET_BACKEND_FACTORY = InMemoryCertificateSecretBackendFactory()


def test_login_cold_root_preserves_unnamed_certificate_before_no_bucket_refusal(tmp_path: Path) -> None:
    """The route snapshot retains explicit certificate settings even without a profile."""
    now = datetime.now(UTC)
    certificate_path = build_pkcs12_bundle(
        tmp_path,
        not_valid_before=now - timedelta(days=1),
        not_valid_after=now + timedelta(days=200),
        name="cold-root-certificate",
        subject_cn="cold-root-certificate",
    )
    cold_root = tmp_path / "cold-root"

    with override_settings(
        cadrumo_storage_root=cold_root,
        cadrumo_active_profile=None,
        cadrumo_certificate_path=certificate_path,
        cadrumo_certificate_password_secret=SecretStr(CERTIFICATE_BUNDLE_INPUT),
        cadrumo_live_tests_enabled="1",
    ) as settings:
        with (
            bundled_indexed_authority().operation() as authority_operation,
            active_auth_projection_span(
                settings=settings,
                certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
                requested_provider=AuthProviderKind.CERTIFICATE.value,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=authority_operation,
            ) as snapshot,
        ):
            assert snapshot.bucket_id is None
            assert snapshot.provider is AuthProviderKind.CERTIFICATE
            assert snapshot.certificate_credentials is not None
            assert snapshot.certificate_credentials.certificate_path == certificate_path

        with bundled_indexed_authority().operation() as operation, pytest.raises(AuthConfigureNoActiveBucketError):
            asyncio.run(
                login_operator_auth(
                    AuthProviderKind.CERTIFICATE.value,
                    certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
                    browser_session_factory=unopened_browser_session_factory,
                    settings=settings,
                    guarded_read_context="",
                    operator_probe_ports=_OPERATOR_PROBE_PORTS,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    authority_operation=operation,
                ),
            )
