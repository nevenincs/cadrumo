"""Real persisted-profile registration fixtures for outer integration tests.

Both doors below publish an encrypted profile capsule through the production
lifecycle.  The CLI-shaped door additionally exercises credential
registration and login, while the minimal door seeds a ready record directly.
They are persistence-backed test setup, so the concrete implementations live
with the persistence adapter test tree rather than ``cadrumo.tests``.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import keyring
import pytest
from keyring.backends.null import Keyring as NullKeyring
from test_support.authority_operation import pinned_operation_for_tests

from .....application.user_profile.lifecycle import ProfileCapsuleLifecycle
from .....core.hashing import sha256_hex
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from .....domain.calculations.registry.tests.tax_id_fixture import runtime_nif_check_letter
from .....domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from .....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileFactValue,
    UserProfileRecord,
    create_user_profile_record,
)
from .....tests.env import temporary_env
from .....tests.live_gate import requires_live_enabled
from ...storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
    seed_test_profile_record,
    upsert_test_profile_facts,
)
from ...storage.tests.secure_sql import isolated_profile_storage_root
from .sealed_profile_world import copy_world_into_storage_root, sealed_profile_world, storage_root_is_unused


@contextmanager
def _profile_authority_scope() -> Generator[PinnedAuthorityOperation]:
    """Build profile fixtures under the same published authority the product reads.

    The profile a fixture seeds is read back by real CLI and TUI invocations,
    which lease the bundled published authority. A record authority minted
    under any other generation pin is refused at the generation guard on the
    first read -- correctly -- so the fixture must lease that same authority
    rather than a source-compiled stand-in with a pin of its own.
    """
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _distinct_valid_nif(profile_id: str, *, operation: PinnedAuthorityOperation) -> str:
    """Return a stable checksum-valid Spanish NIF for ``profile_id``."""
    digest = sha256_hex(profile_id.encode("utf-8"))
    number = int(digest, 16) % 100_000_000
    with validating_governed_facts(operation):
        return f"{number:08d}{runtime_nif_check_letter(number, authority=operation)}"


def register_minimal_profile(
    *,
    profile_id: str | UUID,
    display_name: str | None = None,
    overrides: Mapping[str, str] | None = None,
    record_empty_legal_hold: bool = False,
) -> UserProfileRecord:
    """Publish a complete profile capsule and select it for an integration test."""
    from .....application.evidence.profile_legal_hold import LegalHoldCaseAuthority
    from .....application.filing.retention import try_record_filing_retention_snapshot
    from .....core.identity.profile import canonical_profile_bucket_id

    with _profile_authority_scope() as operation:
        profile_id = canonical_profile_bucket_id(profile_id)
        merged: dict[str, UserProfileFactValue] = dict(REQUIRED_PROFILE_PLACEHOLDERS)
        merged["identity.tax_id"] = _distinct_valid_nif(profile_id, operation=operation)
        if overrides is not None and overrides:
            merged.update(overrides)
        facts = tuple(
            UserProfileFact(path=path, value=value)
            for path, value in merged.items()
            if value is not None and value != ""
        )
        record = create_user_profile_record(
            context=operation.profile_create_context(),
            profile_id=profile_id,
            facts=facts,
            setup_state=ProfileSetupState.COMPLETE,
        )
        seeded = seed_test_profile_record(
            record,
            label=display_name or f"profile-{profile_id}",
        )
        try_record_filing_retention_snapshot(
            bucket_id=profile_id,
            records=(),
            observed_at=datetime.now(UTC),
        )
        if record_empty_legal_hold:
            LegalHoldCaseAuthority().record_open_case_snapshot(
                profile_id=UUID(profile_id),
                open_case_ids=(),
                observed_at=datetime.now(UTC),
            )
        ProfileCapsuleLifecycle().select(profile_id)
        return seeded


def register_cli_profile(
    *,
    label: str,
    facts: Mapping[str, str] | None = None,
    complete: bool = True,
    log_in: bool = True,
) -> str:
    """Give a real CLI-surface test its registered profile, its session live in this process.

    The profile is registered through the production door once per worker for
    each label, fact set and setup state, and an unused storage root receives
    its own copy of that sealed world. A root that already holds a profile, or
    a process with a live session, registers for real beside it. A copy holds
    the real wrapped key, so password sign-in and every custody operation work
    on it; a test whose subject is registration calls the door itself.

    ``log_in=True`` adds a password authentication to a registration that really
    runs. On a copy the published session is already what that login binds: an
    invocation login mints no receipt, so neither state carries to a later process.
    """
    from .....application.user_profile.login_session import authenticate_profile_for_invocation
    from .....application.user_profile.registration import register_profile_with_credentials
    from .....core.config import load_settings, override_settings
    from .....core.paths import effective_storage_root

    with _profile_authority_scope() as operation:
        merged: dict[str, UserProfileFactValue] = dict(REQUIRED_PROFILE_PLACEHOLDERS)
        merged["identity.tax_id"] = _distinct_valid_nif(label, operation=operation)
        if facts is not None and facts:
            merged.update(facts)
        passphrase = load_settings().cadrumo_dev_test_database_password.get_secret_value()
        create_context = operation.profile_create_context()
        decode_context = operation.profile_decode_context()

        def register() -> str:
            with override_settings(cadrumo_profile_kdf_measure_calibration=False):
                profile_id = register_profile_with_credentials(
                    label=label,
                    passphrase=passphrase,
                    facts=tuple(
                        UserProfileFact(path=path, value=value)
                        for path, value in merged.items()
                        if value is not None and value != ""
                    ),
                    profile_create_context=create_context,
                    profile_decode_context=decode_context,
                    authority=pinned_operation_for_tests(),
                ).profile_id
            if complete:
                identity = UUID(profile_id)
                with bound_test_profile_record(identity) as repository:
                    current = repository.load(identity)
                    repository.complete_setup(
                        identity,
                        expected_revision=current.record_revision,
                        expected_content_digest=current.content_digest,
                        authority=operation,
                    )
            return profile_id

        storage_root = effective_storage_root()
        if storage_root_is_unused(storage_root):
            world = sealed_profile_world(("cli profile", label, tuple(sorted(merged.items())), complete), register)
            copy_world_into_storage_root(world, storage_root, profile_decode_context=decode_context)
            return world.profile_id
        profile_id = register()
        if log_in:
            authenticate_profile_for_invocation(
                name=label,
                passphrase_callback=lambda: passphrase,
                profile_decode_context=decode_context,
            )
    return profile_id


_LIVE_PROFILE_LABEL = "live-tests"
_LIVE_PROFILE_BASE = Path(__file__).resolve().parents[6] / ".tmp" / "live-tests"
"""Checkout-local base the live lane keeps its profile and AEAT session state under."""


@dataclass(frozen=True)
class LiveAeatProfile:
    """The logged-in profile the live lane authenticates against AEAT through."""

    storage_root: Path
    label: str
    profile_id: str


@contextmanager
def live_clave_movil_profile_scope(base: Path) -> Generator[LiveAeatProfile]:
    """Create on first use, then log in, the Cl@ve Movil profile named by the environment.

    The profile's fiscal identity is ``CADRUMO_CLAVE_MOVIL_DNI_NIE`` and its
    passphrase the development test password, so a clean checkout can run the
    live lane without a login left behind by an earlier process. Its Cl@ve
    credential facts are persisted in the encrypted profile so contained
    workers can resolve them without inheriting private auth variables. The keyring
    is pinned to a backend that stores nothing, in this process and in every
    child it starts: the login stays process-scoped and no session key reaches
    the operator's OS credential store.
    """
    from .....application.auth.preferences import set_profile_auth_preference
    from .....application.user_profile.login_session import authenticate_profile_for_invocation
    from .....application.workflow.profile_bucket_scan import resolve_profile_bucket
    from .....core.auth_provider import AuthProviderKind
    from .....core.config import load_settings
    from ...storage.master_key.active_session import close_active_bucket_session

    settings = load_settings()
    configured = settings.cadrumo_clave_movil_dni_nie
    tax_id = configured.get_secret_value().strip().upper() if configured is not None else ""
    if not tax_id:
        pytest.fail("CADRUMO_CLAVE_MOVIL_DNI_NIE is not configured after live opt-in")
    support = settings.cadrumo_clave_movil_nie_soporte
    facts = {
        "identity.tax_id": tax_id,
        "auth.numero_soporte": support.get_secret_value() if support is not None else "",
        "auth.fecha_validez": settings.cadrumo_clave_movil_dni_fecha or "",
    }
    passphrase = settings.cadrumo_dev_test_database_password.get_secret_value()
    previous_keyring = keyring.get_keyring()
    keyring.set_keyring(NullKeyring())
    try:
        with (
            temporary_env(PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring"),
            isolated_profile_storage_root(tmp_path=base) as storage_root,
        ):
            try:
                if resolve_profile_bucket(_LIVE_PROFILE_LABEL) is None:
                    profile_id = register_cli_profile(
                        label=_LIVE_PROFILE_LABEL,
                        facts=facts,
                        log_in=False,
                    )
                else:
                    with _profile_authority_scope() as operation:
                        profile_id = authenticate_profile_for_invocation(
                            name=_LIVE_PROFILE_LABEL,
                            passphrase_callback=lambda: passphrase,
                            profile_decode_context=operation.profile_decode_context(),
                        ).bucket_id
                    # A native worker reads the encrypted profile, rather than
                    # inheriting the test runner's private auth environment.
                    upsert_test_profile_facts(
                        profile_id,
                        tuple(UserProfileFact(path=path, value=value) for path, value in facts.items() if value),
                    )
                with _profile_authority_scope() as operation:
                    set_profile_auth_preference(
                        profile_id=profile_id,
                        provider=AuthProviderKind.CLAVE_MOVIL,
                        route=None,
                        profile_decode_context=operation.profile_decode_context(),
                        authority=operation,
                    )
                yield LiveAeatProfile(storage_root=storage_root, label=_LIVE_PROFILE_LABEL, profile_id=profile_id)
            finally:
                close_active_bucket_session()
    finally:
        keyring.set_keyring(previous_keyring)


@pytest.fixture
def live_clave_movil_profile() -> Iterator[LiveAeatProfile]:
    """Yield the live lane's logged-in Cl@ve Movil profile, after the live opt-in gate."""
    requires_live_enabled()
    with live_clave_movil_profile_scope(_LIVE_PROFILE_BASE) as profile:
        yield profile


__all__ = [
    "LiveAeatProfile",
    "live_clave_movil_profile",
    "live_clave_movil_profile_scope",
    "register_cli_profile",
    "register_minimal_profile",
]
