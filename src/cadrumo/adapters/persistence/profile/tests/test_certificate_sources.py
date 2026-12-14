"""Persistence integration tests for the named multi-certificate source registry.

Exercises the application service against a real workflow-state
repository (secure-object persisted, encrypted at rest). Application-owned
capabilities are bound explicitly at this outer seam.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr

from cadrumo.adapters.persistence.profile.tests.operator_projection_test_support import (
    configure_operator_auth,
    inspect_operator_auth,
    state_projection_read_ports,
)
from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.adapters.persistence.storage.tests.profile_storage_root_fixture import bucket_session_storage_fixture
from cadrumo.application.auth import certificate_sources
from cadrumo.application.auth.certificate_source_operations import (
    list_operator_certificate_sources,
    register_operator_certificate_source,
    remove_operator_certificate_source,
    select_operator_certificate_source,
    set_operator_certificate_source_secret,
)
from cadrumo.application.auth.credentials import resolve_active_certificate_credentials
from cadrumo.application.auth.operator_results import CertificateSourceNotFoundError
from cadrumo.application.auth.tests.certificate_secret_fakes import InMemoryCertificateSecretBackendFactory
from cadrumo.application.tests.operator_probe_fakes import fake_operator_probe_ports
from cadrumo.application.tests.operator_scope_fakes import (
    build_inward_operator_scope_ports_for_active_route,
)
from cadrumo.application.workflow.persistence import workflow_state_repository
from cadrumo.core.config import Settings
from cadrumo.domain.calculations.registry.authority import (
    bundled_indexed_authority as bundled_indexed_authority,
)

_OPERATOR_SCOPE_PORTS = build_inward_operator_scope_ports_for_active_route()

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

#: This module's OWN bucket. A bucket shared with a sibling module makes
#: the two suites' isolation fixtures interchangeable and puts both on one
#: bucket-scoped master-key session in the same run.
_BUCKET_ID = "c0000001-0000-4000-8000-000000000001"
_PROFILE_LABEL = "gestor-multi-cert"
_OPERATOR_PROBE_PORTS = fake_operator_probe_ports()
_CERTIFICATE_SECRET_BACKEND_FACTORY = InMemoryCertificateSecretBackendFactory()


def _register_operator_profile() -> None:
    """Publish the operator profile capsule before anything reads its bucket."""
    register_minimal_profile(
        profile_id=_BUCKET_ID,
        display_name=_PROFILE_LABEL,
    )


_isolated_backend = bucket_session_storage_fixture(_BUCKET_ID)


def test_register_two_sources_are_both_enumerable(tmp_path: Path) -> None:
    """Registering two named certificate sources makes both listable.

    A gestor manages several entities (their own personal certificate
    plus at least one apoderado certificate); the registry must
    enumerate every registered source, not only the most recently
    registered one.
    """
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        personal = tmp_path / "personal.p12"
        personal.write_bytes(b"placeholder personal cert")
        apoderado = tmp_path / "apoderado-acme.p12"
        apoderado.write_bytes(b"placeholder apoderado cert")

        register_operator_certificate_source(
            name="personal",
            certificate_path=personal,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        register_operator_certificate_source(
            name="apoderado-acme",
            certificate_path=apoderado,
            friendly_name="ACME SL",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        report = list_operator_certificate_sources(
            certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )

        names = {source.name for source in report.sources}
        assert names == {"personal", "apoderado-acme"}, f"both sources must be enumerable — got {names!r}"
        by_name = {source.name: source for source in report.sources}
        assert by_name["personal"].certificate_path == str(personal)
        assert by_name["apoderado-acme"].certificate_path == str(apoderado)
        assert by_name["apoderado-acme"].friendly_name == "ACME SL"


def test_select_one_source_activates_it_and_leaves_the_other_inactive(tmp_path: Path) -> None:
    """Selecting one registered source marks only that source active.

    The other stays registered but inactive: selection is exclusive
    across the registry, and the canonical projection resolves the selected
    record without copying it into the unnamed-credential field.
    """
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        personal = tmp_path / "personal.p12"
        personal.write_bytes(b"placeholder personal cert")
        apoderado = tmp_path / "apoderado-acme.p12"
        apoderado.write_bytes(b"placeholder apoderado cert")

        configure_operator_auth("certificate", operator_scope_ports=_OPERATOR_SCOPE_PORTS)
        register_operator_certificate_source(
            name="personal",
            certificate_path=personal,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        register_operator_certificate_source(
            name="apoderado-acme",
            certificate_path=apoderado,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        result = select_operator_certificate_source(
            name="apoderado-acme",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        assert result.name == "apoderado-acme"
        assert result.active is True
        assert result.certificate_path == str(apoderado)

        report = list_operator_certificate_sources(
            certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )
        by_name = {source.name: source for source in report.sources}
        assert by_name["apoderado-acme"].active is True
        assert by_name["personal"].active is False, "the non-selected source must stay registered but inactive"
        assert report.active_source == "apoderado-acme"

        # `auth status` resolves the selected source through the canonical
        # credential projection.
        status = inspect_operator_auth(
            certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
            operator_probe_ports=_OPERATOR_PROBE_PORTS,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            read_ports=state_projection_read_ports(operation=_certificate_authority_operation_for_test),
        )
        assert status.certificate_path == str(apoderado)


def test_selecting_a_second_source_switches_the_active_selection(tmp_path: Path) -> None:
    """Selecting a different source moves the active marker, it does not accumulate."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        personal = tmp_path / "personal.p12"
        personal.write_bytes(b"placeholder personal cert")
        apoderado = tmp_path / "apoderado-acme.p12"
        apoderado.write_bytes(b"placeholder apoderado cert")

        register_operator_certificate_source(
            name="personal",
            certificate_path=personal,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        register_operator_certificate_source(
            name="apoderado-acme",
            certificate_path=apoderado,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        select_operator_certificate_source(
            name="personal",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        select_operator_certificate_source(
            name="apoderado-acme",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        report = list_operator_certificate_sources(
            certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )
        active_names = {source.name for source in report.sources if source.active}
        assert active_names == {"apoderado-acme"}, f"exactly one source must be active — got {active_names!r}"


def test_selecting_an_unregistered_source_refuses(tmp_path: Path) -> None:
    """Selecting a name that was never registered raises a typed refusal, not a silent no-op."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()

        with pytest.raises(CertificateSourceNotFoundError):
            select_operator_certificate_source(
                name="does-not-exist",
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
            )


def test_state_source_refusal_is_the_registered_public_contract() -> None:
    """The state transform raises the sole public auth error, not a parallel KeyError."""
    _register_operator_profile()

    with pytest.raises(CertificateSourceNotFoundError) as refusal:
        certificate_sources.select_certificate_source(
            workflow_state_repository().load(),
            name="does-not-exist",
        )

    assert type(refusal.value) is CertificateSourceNotFoundError
    assert certificate_sources.CertificateSourceNotFoundError is CertificateSourceNotFoundError
    assert CertificateSourceNotFoundError.__module__ == "cadrumo.application.auth.operator_results"


def test_re_registering_an_existing_name_repoints_its_path(tmp_path: Path) -> None:
    """Re-registering a name updates its path in place rather than erroring or duplicating."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        original = tmp_path / "personal-v1.p12"
        original.write_bytes(b"v1")
        renewed = tmp_path / "personal-v2.p12"
        renewed.write_bytes(b"v2")

        register_operator_certificate_source(
            name="personal",
            certificate_path=original,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        register_operator_certificate_source(
            name="personal",
            certificate_path=renewed,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        report = list_operator_certificate_sources(
            certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )
        assert len(report.sources) == 1, "re-registering the same name must not duplicate the entry"
        assert report.sources[0].certificate_path == str(renewed)


def test_remove_source_clears_registration_and_active_selection(tmp_path: Path) -> None:
    """Removing the active source makes its certificate path unusable."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        personal = tmp_path / "personal.p12"
        personal.write_bytes(b"placeholder personal cert")

        register_operator_certificate_source(
            name="personal",
            certificate_path=personal,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        select_operator_certificate_source(
            name="personal",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        result = remove_operator_certificate_source(
            name="personal",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        assert result.removed is True
        report = list_operator_certificate_sources(
            certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )
        assert report.sources == ()
        assert report.active_source == ""
        reloaded = workflow_state_repository().load()
        assert reloaded.auth.certificate_path is None
        credentials = resolve_active_certificate_credentials(
            certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
            settings=Settings(
                cadrumo_certificate_path=None,
                cadrumo_certificate_password_secret=None,
            ),
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        assert credentials.certificate_path is None
        assert credentials.source_name is None


def test_remove_unregistered_source_is_a_no_op() -> None:
    """Removing a name that was never registered is a no-op, not an error."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        _register_operator_profile()

        result = remove_operator_certificate_source(
            name="never-registered", operator_scope_ports=_OPERATOR_SCOPE_PORTS, operation=_authority_operation_for_test
        )

        assert result.removed is False


def test_certificate_source_registry_roundtrips_through_encrypted_workflow_state(tmp_path: Path) -> None:
    """The registry survives a save/reload cycle through the real secure-object repository.

    ``register_operator_certificate_source`` persists via the same
    encrypted :class:`adapters.persistence.storage.SecureObjectRepository`
    path ``configure_operator_auth`` uses; a fresh
    ``workflow_state_repository().load()`` must reproduce every
    registered source and the active selection exactly.
    """
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        personal = tmp_path / "personal.p12"
        personal.write_bytes(b"placeholder personal cert")
        apoderado = tmp_path / "apoderado-acme.p12"
        apoderado.write_bytes(b"placeholder apoderado cert")

        register_operator_certificate_source(
            name="personal",
            certificate_path=personal,
            friendly_name="Yo mismo",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        register_operator_certificate_source(
            name="apoderado-acme",
            certificate_path=apoderado,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        select_operator_certificate_source(
            name="apoderado-acme",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        reloaded = workflow_state_repository().load()

        assert set(reloaded.auth.certificate_sources) == {"personal", "apoderado-acme"}
        assert reloaded.auth.certificate_sources["personal"].certificate_path == str(personal)
        assert reloaded.auth.certificate_sources["personal"].friendly_name == "Yo mismo"
        assert reloaded.auth.certificate_sources["apoderado-acme"].certificate_path == str(apoderado)
        assert reloaded.auth.active_certificate_source == "apoderado-acme"
        assert reloaded.auth.certificate_path is None


def test_the_listing_says_which_sources_hold_a_password_in_the_store_the_password_change_writes(
    tmp_path: Path,
) -> None:
    """A source lists ``has_secret`` exactly when a password is stored under its name.

    The password is set through the real password verb into the same secure
    store the listing reads; a source without one lists none, and a store that
    cannot be read fails the listing rather than claiming no password.
    """
    secrets = InMemoryCertificateSecretBackendFactory()
    with bundled_indexed_authority().operation() as operation:
        _register_operator_profile()
        for name in ("personal", "apoderado-acme"):
            certificate = tmp_path / f"{name}.p12"
            certificate.write_bytes(b"placeholder cert")
            register_operator_certificate_source(
                name=name,
                certificate_path=certificate,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            )
        set_operator_certificate_source_secret(
            name="personal",
            secret=SecretStr("synthetic-passphrase"),
            certificate_secret_backend_factory=secrets,
            operation=operation,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )

        report = list_operator_certificate_sources(
            certificate_secret_backend_factory=secrets,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )

        assert {source.name: source.has_secret for source in report.sources} == {
            "apoderado-acme": False,
            "personal": True,
        }
        assert "synthetic-passphrase" not in report.model_dump_json()
        secrets.make_unreadable()
        with pytest.raises(OSError, match="cannot be read"):
            list_operator_certificate_sources(
                certificate_secret_backend_factory=secrets,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            )
