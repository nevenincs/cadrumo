"""Real-behavior tests for the certificate-secret backend abstraction.

Exercises :mod:`~adapters.persistence.storage.certificate_secret_backend` against a
real encrypted :class:`~adapters.persistence.storage.SecretStore` (an
:class:`~cadrumo.adapters.persistence.storage.tests.ephemeral_bucket_session.EphemeralBucketSession`
under a real :class:`~adapters.persistence.storage.blob_store.EncryptedBlobStore`
— no mocks or fakes) and the operator verbs
(:func:`~application.auth.set_operator_certificate_source_secret`,
:func:`~application.auth.remove_operator_certificate_source_secret`,
:func:`~application.auth.resolve_certificate_source_secret`) against a
real workflow-state repository, mirroring the pattern already
established for the sibling certificate-source registry tests.

Also pins the post-cutover surface: named certificate secrets have exactly
one storage authority (encrypted secure storage), so the deleted keyring
backend, backend-kind selector, backend factory, and unavailable error must
be absent from the backend module.

See Also:
:mod:`~adapters.persistence.storage.certificate_secret_backend`
        Sole secure-storage certificate-secret backend contract under test.
    :class:`~adapters.persistence.storage.certificate_secret_backend.SecureStorageCertificateSecretBackend`
        Bucket-scoped backend exercised with a real encrypted store.
    :class:`~adapters.persistence.storage.secret_store.store.SecretStore`
        Encrypted secret substrate used for certificate passphrase persistence.
    :class:`~adapters.persistence.storage.blob_store.EncryptedBlobStore`
        Blob encryption layer backing the isolated real-behavior store.
    :func:`~application.auth.certificate_source_operations.set_operator_certificate_source_secret`
        Operator-facing mutation verb whose redaction and rotation behavior is
        covered by the integration cases.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest
from pydantic import SecretStr, ValidationError

from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.adapters.persistence.storage import certificate_secret_backend
from cadrumo.adapters.persistence.storage.blob_store.blob_store import EncryptedBlobStore
from cadrumo.adapters.persistence.storage.certificate_secret_backend import (
    SecureStorageCertificateSecretBackend,
    build_certificate_secret_backend,
)
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.secret_store.store import SecretStore
from cadrumo.adapters.persistence.storage.tests.profile_storage_root_fixture import bucket_session_storage_fixture
from cadrumo.application.auth.certificate_source_operations import (
    register_operator_certificate_source,
    remove_operator_certificate_source_secret,
    set_operator_certificate_source_secret,
)
from cadrumo.application.auth.credentials import resolve_certificate_source_secret
from cadrumo.application.auth.operator_results import CertificateSourceNotFoundError
from cadrumo.domain.calculations.registry.authority import (
    bundled_indexed_authority,
)

from .ephemeral_bucket_session import EphemeralBucketSession

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_RETIRED_KEYRING_SYMBOLS = (
    "KeyringCertificateSecretBackend",
    "CertificateSecretBackendKind",
    "CertificateSecretBackendUnavailableError",
    "CertificateSecretNotFoundError",
    "certificate_secret_backend",
)

_BUCKET_ID = "44444444-4444-4444-8444-444444444444"
_OTHER_BUCKET_ID = "55555555-5555-4555-8555-555555555555"
_PROFILE_LABEL = "gestor-cert-secret"


def _register_operator_profile() -> None:
    register_minimal_profile(
        profile_id=_BUCKET_ID,
        display_name=_PROFILE_LABEL,
    )


isolated_backend = bucket_session_storage_fixture(_BUCKET_ID)
"""Open an isolated storage root plus an active bucket session for the whole test.

Mirrors the sibling ``test_certificate_sources_check.py`` fixture.
"""


# ---------------------------------------------------------------------------
# Pure backend unit tests: SecureStorageCertificateSecretBackend against a
# real, isolated SecretStore (no active-bucket session required).
# ---------------------------------------------------------------------------


@pytest.fixture
def secret_store(tmp_path: Path) -> Iterator[SecretStore]:
    with EphemeralBucketSession():
        yield SecretStore(
            store_dir=tmp_path / "fallback-store",
            blob_store=EncryptedBlobStore(root_dir=tmp_path / "store-root"),
        )


def test_secure_storage_backend_roundtrips_a_secret(secret_store: SecretStore) -> None:
    """A secret set through the backend is readable back through the same backend."""
    backend = SecureStorageCertificateSecretBackend(bucket_id=_BUCKET_ID, store=secret_store)

    backend.set("personal", SecretStr("correct-horse-battery-staple"))
    resolved = backend.get("personal")

    assert resolved is not None
    assert resolved.get_secret_value() == "correct-horse-battery-staple"


def test_secure_storage_backend_get_is_none_when_unset(secret_store: SecretStore) -> None:
    """A source with no registered secret resolves to ``None``, not an error."""
    backend = SecureStorageCertificateSecretBackend(bucket_id=_BUCKET_ID, store=secret_store)

    assert backend.get("never-registered") is None


def test_secure_storage_backend_set_rotates_an_existing_secret(secret_store: SecretStore) -> None:
    """Calling ``set`` again on the same name replaces the prior secret (rotation)."""
    backend = SecureStorageCertificateSecretBackend(bucket_id=_BUCKET_ID, store=secret_store)

    backend.set("personal", SecretStr("old-passphrase"))
    backend.set("personal", SecretStr("new-passphrase"))
    resolved = backend.get("personal")

    assert resolved is not None
    assert resolved.get_secret_value() == "new-passphrase"


def test_secure_storage_backend_remove_is_idempotent(secret_store: SecretStore) -> None:
    """Removing a secret returns ``True`` once, then ``False`` on a repeat call (no-op)."""
    backend = SecureStorageCertificateSecretBackend(bucket_id=_BUCKET_ID, store=secret_store)
    backend.set("personal", SecretStr("passphrase"))

    first = backend.remove("personal")
    second = backend.remove("personal")

    assert first is True
    assert second is False
    assert backend.get("personal") is None


def test_secure_storage_backend_scopes_secrets_by_bucket(secret_store: SecretStore) -> None:
    """Two profile buckets never see each other's certificate secrets."""
    backend_a = SecureStorageCertificateSecretBackend(bucket_id=_BUCKET_ID, store=secret_store)
    backend_b = SecureStorageCertificateSecretBackend(bucket_id=_OTHER_BUCKET_ID, store=secret_store)

    backend_a.set("personal", SecretStr("bucket-a-secret"))

    assert backend_b.get("personal") is None


def test_secure_storage_backend_never_leaks_secret_in_repr(secret_store: SecretStore) -> None:
    """The resolved :class:`~pydantic.SecretStr` never leaks its value via ``repr``."""
    backend = SecureStorageCertificateSecretBackend(bucket_id=_BUCKET_ID, store=secret_store)
    backend.set("personal", SecretStr("do-not-leak-me"))

    resolved = backend.get("personal")

    assert resolved is not None
    assert "do-not-leak-me" not in repr(resolved)
    assert "do-not-leak-me" not in str(resolved)


def test_secure_storage_backend_request_witness_is_stable_keyed_and_secret_free(
    secret_store: SecretStore,
) -> None:
    """Retry matching uses a stable master-keyed witness, never the secret value."""
    backend = SecureStorageCertificateSecretBackend(bucket_id=_BUCKET_ID, store=secret_store)

    first = backend.request_witness("personal", SecretStr("do-not-persist-in-workflow"))
    repeated = backend.request_witness("personal", SecretStr("do-not-persist-in-workflow"))
    different = backend.request_witness("personal", SecretStr("different-secret"))

    assert first == repeated
    assert first != different
    assert len(first) == 64
    assert "do-not-persist-in-workflow" not in first


# ---------------------------------------------------------------------------
# Operator-verb integration tests: the CLI-facing service functions, wired
# through a real workflow-state repository and the active profile bucket's own
# encrypted secret store (opened by the ``isolated_backend`` autouse fixture).
# ---------------------------------------------------------------------------


def test_set_operator_certificate_source_secret_requires_a_registered_source() -> None:
    """Binding a secret to an unregistered source name is refused, not silently created."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()

        with pytest.raises(CertificateSourceNotFoundError):
            set_operator_certificate_source_secret(
                certificate_secret_backend_factory=build_certificate_secret_backend,
                name="ghost",
                secret=SecretStr("passphrase"),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
            )


def test_set_then_resolve_roundtrips_the_secret(tmp_path: Path) -> None:
    """A secret set via the operator verb is resolvable via the operator resolver."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        cert_path = tmp_path / "personal.p12"
        cert_path.write_bytes(b"placeholder cert")
        register_operator_certificate_source(
            name="personal",
            certificate_path=cert_path,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        result = set_operator_certificate_source_secret(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            name="personal",
            secret=SecretStr("correct-horse-battery-staple"),
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        assert result.name == "personal"
        assert result.has_secret is True
        assert result.rotated is False

        resolved = resolve_certificate_source_secret(
            name="personal",
            bucket_id=_BUCKET_ID,
            certificate_secret_backend_factory=build_certificate_secret_backend,
        )
        assert resolved is not None
        assert resolved.get_secret_value() == "correct-horse-battery-staple"


def test_set_operator_certificate_source_secret_never_carries_secret_in_result(
    tmp_path: Path,
) -> None:
    """The mutation result never carries the secret value itself, only its presence."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        cert_path = tmp_path / "personal.p12"
        cert_path.write_bytes(b"placeholder cert")
        register_operator_certificate_source(
            name="personal",
            certificate_path=cert_path,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        result = set_operator_certificate_source_secret(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            name="personal",
            secret=SecretStr("do-not-leak-me"),
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        assert "do-not-leak-me" not in repr(result)
        assert "do-not-leak-me" not in result.model_dump_json()


def test_set_operator_certificate_source_secret_twice_reports_rotated(
    tmp_path: Path,
) -> None:
    """A second ``set`` call on the same source reports ``rotated=True``."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        cert_path = tmp_path / "personal.p12"
        cert_path.write_bytes(b"placeholder cert")
        register_operator_certificate_source(
            name="personal",
            certificate_path=cert_path,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        first = set_operator_certificate_source_secret(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            name="personal",
            secret=SecretStr("old-passphrase"),
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        second = set_operator_certificate_source_secret(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            name="personal",
            secret=SecretStr("new-passphrase"),
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        assert first.rotated is False
        assert second.rotated is True
        resolved = resolve_certificate_source_secret(
            name="personal",
            bucket_id=_BUCKET_ID,
            certificate_secret_backend_factory=build_certificate_secret_backend,
        )
        assert resolved is not None
        assert resolved.get_secret_value() == "new-passphrase"


def test_remove_operator_certificate_source_secret_is_idempotent(
    tmp_path: Path,
) -> None:
    """Removing a certificate source's secret twice is a no-op the second time."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        cert_path = tmp_path / "personal.p12"
        cert_path.write_bytes(b"placeholder cert")
        register_operator_certificate_source(
            name="personal",
            certificate_path=cert_path,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        set_operator_certificate_source_secret(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            name="personal",
            secret=SecretStr("passphrase"),
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        first = remove_operator_certificate_source_secret(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            name="personal",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )
        second = remove_operator_certificate_source_secret(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            name="personal",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        assert first.removed is True
        assert second.removed is False
        assert (
            resolve_certificate_source_secret(
                name="personal",
                bucket_id=_BUCKET_ID,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            is None
        )


def test_resolve_certificate_source_secret_is_none_when_never_set(
    tmp_path: Path,
) -> None:
    """A registered source with no bound secret resolves to ``None``."""
    with bundled_indexed_authority().operation() as _certificate_authority_operation_for_test:
        _register_operator_profile()
        cert_path = tmp_path / "personal.p12"
        cert_path.write_bytes(b"placeholder cert")
        register_operator_certificate_source(
            name="personal",
            certificate_path=cert_path,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=_certificate_authority_operation_for_test,
        )

        assert (
            resolve_certificate_source_secret(
                name="personal",
                bucket_id=_BUCKET_ID,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            is None
        )


# ---------------------------------------------------------------------------
# Post-cutover surface: no certificate keyring backend, selector, factory,
# fallback, migration, probe, or cleanup path survives. Secure storage is the
# sole authority.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("symbol", _RETIRED_KEYRING_SYMBOLS)
def test_retired_keyring_symbol_absent_from_backend_module(symbol: str) -> None:
    """The keyring backend, backend-kind selector, factory, and errors are deleted."""
    assert not hasattr(certificate_secret_backend, symbol), (
        f"{symbol} must be deleted from the certificate-secret backend module"
    )


def test_secure_storage_backend_is_the_only_public_backend() -> None:
    """The module exposes exactly the live secure-storage backend.

    No backend-descriptor label survives: named certificate secrets have a
    single storage authority, so there is no backend name to select or project.
    """
    assert set(certificate_secret_backend.__all__) == {
        "SecureStorageCertificateSecretBackend",
        "build_certificate_secret_backend",
    }
    assert not hasattr(certificate_secret_backend, "SECURE_STORAGE_BACKEND_LABEL")


class TestSecretStoreNaturalKey:
    """The secret key addresses exactly the spellings the registry can persist.

    The key helper used to strip for itself while the durable
    :class:`~application.auth.models.CertificateSourceRecord` preserved padding.
    A source persisted as ``" personal "`` therefore had its passphrase filed
    under ``"personal"``, so two distinct persisted names aliased onto one
    secret. Both sides now share the canonical name contract, so the key can
    only address a name the registry would itself accept.
    """

    def test_padded_and_canonical_names_address_one_secret(self) -> None:
        canonical = certificate_secret_backend.secret_store_key(bucket_id="bucket", name="personal")
        assert certificate_secret_backend.secret_store_key(bucket_id="bucket", name="  personal  ") == canonical
        assert canonical.endswith(":personal")

    def test_blank_after_strip_name_is_refused(self) -> None:
        """A key the registry could never hold a record for must not be mintable."""
        for blank in ("", "   ", "\t"):
            with pytest.raises(ValidationError):
                certificate_secret_backend.secret_store_key(bucket_id="bucket", name=blank)

    def test_overlength_name_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            certificate_secret_backend.secret_store_key(bucket_id="bucket", name="x" * 257)
        assert certificate_secret_backend.secret_store_key(bucket_id="bucket", name="x" * 256)

    def test_distinct_names_stay_distinct(self) -> None:
        """Canonicalisation must not collapse genuinely different sources."""
        assert certificate_secret_backend.secret_store_key(
            bucket_id="bucket", name="personal"
        ) != certificate_secret_backend.secret_store_key(bucket_id="bucket", name="apoderado")

    def test_bucket_scoping_survives(self) -> None:
        assert certificate_secret_backend.secret_store_key(
            bucket_id="a", name="personal"
        ) != certificate_secret_backend.secret_store_key(bucket_id="b", name="personal")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["clave_permanente", "certificate"])
async def test_protected_authentication_password_is_persisted_and_reloaded(
    isolated_backend: None,
    provider: Literal["clave_permanente", "certificate"],
) -> None:
    """The setup operation writes encrypted credentials reused by a fresh projection."""
    import json
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from typing import cast

    from cadrumo.application.auth.credential_operations import (
        AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
        AuthCredentialSaveExecutor,
        AuthCredentialSaveRequest,
    )
    from cadrumo.application.auth.credentials import active_auth_projection_span
    from cadrumo.application.auth.operation_definitions import AuthOperationPorts
    from cadrumo.application.operations.models import OperationRequest
    from cadrumo.application.operations.owner import OperationExecutorContext
    from cadrumo.core.config import load_settings
    from cadrumo.core.operations import OperationEffect, profile_operation_subject

    _register_operator_profile()
    synthetic_value = "synthetic-login-password"
    encoded = bytearray(json.dumps({"password": synthetic_value}).encode())
    saved_results = []
    effects = []

    class Secrets:
        @asynccontextmanager
        async def consume(self):
            try:
                yield memoryview(encoded)
            finally:
                encoded[:] = b"\0" * len(encoded)

    class Cancellation:
        @asynccontextmanager
        async def irreversible_section(self):
            yield

    class Events:
        async def phase(self, value):
            pass

        async def effect(self, value):
            effects.append(value)

    class Operands:
        async def put(self, value, *, written_at):
            saved_results.append(value)
            return "b" * 64

    ports = cast(
        AuthOperationPorts,
        cast(
            object,
            SimpleNamespace(
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            ),
        ),
    )
    executor = AuthCredentialSaveExecutor(ports=ports)
    request = OperationRequest[AuthCredentialSaveRequest](
        definition_id=AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET_ID),
        payload=AuthCredentialSaveRequest(provider=provider),
    )
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(
            ephemeral_secret=Secrets(),
            cancellation=Cancellation(),
            events=Events(),
            operands=Operands(),
        ),
    )
    assert await executor.execute(request, context) == "b" * 64
    with (
        bundled_indexed_authority().operation() as operation,
        active_auth_projection_span(
            requested_provider=provider,
            certificate_secret_backend_factory=build_certificate_secret_backend,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            settings=load_settings(),
            operation=operation,
        ) as snapshot,
    ):
        if provider == "certificate":
            assert snapshot.certificate_credentials is not None
            actual = snapshot.certificate_credentials.password
        else:
            actual = snapshot.clave_permanente_password
        assert actual is not None
        assert actual.get_secret_value() == synthetic_value
    assert effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert synthetic_value not in saved_results[0].model_dump_json()
    assert not any(encoded)

    from cadrumo.application.auth.operator_revocation import reset_operator_auth

    with bundled_indexed_authority().operation() as operation:
        reset = reset_operator_auth(
            provider=provider,
            certificate_secret_backend_factory=build_certificate_secret_backend,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )
    assert reset.removed_certificate_secrets == 1
    with (
        bundled_indexed_authority().operation() as operation,
        active_auth_projection_span(
            requested_provider=provider,
            certificate_secret_backend_factory=build_certificate_secret_backend,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ) as snapshot,
    ):
        if provider == "certificate":
            assert snapshot.certificate_credentials is not None
            actual = snapshot.certificate_credentials.password
        else:
            actual = snapshot.clave_permanente_password
        assert actual is None


def test_certificate_path_edit_updates_the_selected_named_source(tmp_path: Path, isolated_backend: None) -> None:
    """Setup edits the effective certificate and leaves its password bound to that source."""
    from cadrumo.application.auth.certificate_source_operations import select_operator_certificate_source
    from cadrumo.application.auth.credentials import resolve_active_certificate_credentials
    from cadrumo.application.auth.operator import configure_operator_auth

    _register_operator_profile()
    previous, replacement = tmp_path / "previous.p12", tmp_path / "replacement.p12"
    previous.write_bytes(b"synthetic previous certificate")
    replacement.write_bytes(b"synthetic replacement certificate")
    with bundled_indexed_authority().operation() as operation:
        register_operator_certificate_source(
            name="personal",
            certificate_path=previous,
            friendly_name="Synthetic personal",
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )
        select_operator_certificate_source(
            name="personal", operator_scope_ports=_OPERATOR_SCOPE_PORTS, operation=operation
        )
        configure_operator_auth(
            "certificate",
            certificate_path=replacement,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )
        set_operator_certificate_source_secret(
            name="personal",
            secret=SecretStr("synthetic-replacement-password"),
            certificate_secret_backend_factory=build_certificate_secret_backend,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )
    with bundled_indexed_authority().operation() as operation:
        credentials = resolve_active_certificate_credentials(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        )
    assert credentials.source_name == "personal"
    assert credentials.certificate_path == replacement
    assert credentials.friendly_name == "Synthetic personal"
    assert credentials.password is not None
    assert credentials.password.get_secret_value() == "synthetic-replacement-password"
