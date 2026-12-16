"""A real profile the repository TUI harness owns, created once and reused.

The login and manager surfaces render nothing meaningful without a real
profile behind them, and registration needs a
storage root it is allowed to write into. So the harness keeps its own
root and creates a real profile in it through the real registration door:
real Argon2id derivation, real AEAD, real manifest. Nothing here is a
stand-in, because a stand-in would make every reading about the stand-in.

The root is the harness's own, never the operator's. Sensitive financial
data stays where it always does — inside the encrypted store this root
provides — outside the source tree under the configured local-storage root.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from test_support.authority_operation import pinned_operation_for_tests

from ....adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
)
from ....adapters.persistence.storage.tests.profile_session_setup import reset_test_profile_session
from ....adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from ....core.config import load_settings
from ....domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH

if TYPE_CHECKING:
    from collections.abc import Callable

    from ....application.user_profile.recovery_custody import ProfileRecoveryEnrollment
    from ..secret.registration import RecoveryEnrollmentAttempt, RegistrationAttempt

WORKSPACE_ENV_VAR = "CADRUMO_TUI_WORKSPACE"

_STATE_ROOT = load_settings().cadrumo_storage_root / "development" / "tui"


def workspace() -> Path:
    """This caller's private corner of the harness state.

    Concurrent reviewers each need their own session journal AND their own
    storage root: one shared journal means every ``open`` clobbers someone
    else's walk, and one shared root means two delegated clients contend on the same
    SQLite bucket and active-profile pointer. Set
    ``CADRUMO_TUI_WORKSPACE`` to a name per reviewer and neither can
    happen.
    """
    name = os.environ.get(WORKSPACE_ENV_VAR, "").strip() or "default"
    return _STATE_ROOT / name


STATE_DIR = workspace()
"""Where this caller keeps its root, session and screenshots outside source."""

CREDENTIAL_ENV_VAR = "CADRUMO_TUI_HARNESS_PASSPHRASE"

_DEFAULT_CREDENTIAL_INPUT = "tui-harness-operator-secret"

PROFILE_LABEL = "Harness Subject"


def passphrase() -> str:
    """The harness profile's passphrase.

    One passphrase for the whole root, because the master key is
    root-wide: profiles in one root are unwrapped by one passphrase, so a
    per-profile secret is not a state this application can be in.
    """
    return os.environ.get(CREDENTIAL_ENV_VAR) or _DEFAULT_CREDENTIAL_INPUT


@contextmanager
def harness_storage(*, fresh: bool = False, namespace: str = "profile") -> Generator[Path]:
    """Enter the harness's own storage root for the duration of a block.

    The devtool owns this isolated configuration seam rather than importing a
    test helper. Its persistent root is still caller-private and encrypted;
    the context simply makes that root the active application configuration.
    """
    if not namespace.strip():
        raise ValueError("devtool storage namespace must not be blank")
    root = workspace() / ("fresh" if fresh else namespace)
    root.mkdir(parents=True, exist_ok=True)
    # The visual harness still drives registration, login, and Profile manager
    # components against real encrypted test storage. Those application doors
    # need their profile persistence bindings while the pilot is active.
    from ...adapter_composition import profile_adapter_composition

    with isolated_profile_storage_root(tmp_path=root) as storage_root, profile_adapter_composition():
        yield storage_root


def ensure_profile() -> str:
    """Return the harness profile's bucket id, creating it if absent.

    Registration leaves the new profile unlocked; the session is closed
    again before returning so the login surface meets the locked machine
    it exists for. Caller must already be inside :func:`harness_storage`.
    """
    from ....application.workflow.profile_bucket_scan import list_profile_buckets

    existing = list_profile_buckets()
    if existing:
        return next(iter(existing))

    from ....application.user_profile.registration import register_profile_with_credentials
    from ....domain.calculations.registry.authority import bundled_indexed_authority
    from ....domain.user_profile.values import UserProfileFact

    # Registration validates facts against registry authority, so it runs under a real lease.
    with bundled_indexed_authority().operation():
        profile_create_context, profile_decode_context = profile_authority_contexts()
        outcome = register_profile_with_credentials(
            label=PROFILE_LABEL,
            passphrase=passphrase(),
            facts=(UserProfileFact(path=PROFILE_OUTPUT_LANGUAGE_PATH, value="es"),),
            profile_create_context=profile_create_context,
            profile_decode_context=profile_decode_context,
            authority=pinned_operation_for_tests(),
        )
    reset_test_profile_session()
    return outcome.bucket_id


def registration_attempt(
    label: str,
    candidate_passphrase: str,
    output_language: str,
) -> RegistrationAttempt:
    """Expose the production registration door under the devtool home.

    The adaptation itself belongs to the screen's own package, so the harness
    drives exactly the door the installed session drives rather than a second
    implementation that could disagree with it.
    """
    from ..secret.registration import build_profile_registration_attempt

    return build_profile_registration_attempt(label, candidate_passphrase, output_language)


def recovery_enrollment_attempt(
    profile_id: str,
    current_passphrase: str,
    recovery_handover: Callable[[ProfileRecoveryEnrollment], str],
) -> RecoveryEnrollmentAttempt:
    """Expose the production recovery-enrolment door under the devtool home.

    Same reasoning as :func:`registration_attempt`: the optional offer that
    follows creation is driven through the door the installed session drives.
    """
    from ..secret.registration import build_profile_recovery_enrollment_attempt

    return build_profile_recovery_enrollment_attempt(profile_id, current_passphrase, recovery_handover)


def ensure_session() -> str:
    """Unlock the harness profile and return its bucket id.

    The manager surface reads through the active-profile pointer, so an
    existing-but-locked profile is not enough for it. Unlocking goes
    through the real login door — real derivation, real unwrap — because
    a surface rendered over a stand-in session would be a reading about
    the stand-in.

    The session is pinned to the real published authority, the one the
    surfaces themselves open. Outside a lease the context helper answers a
    fixture pin instead, and every surface reading the profile record then
    refuses on the generation mismatch.
    """
    from ....application.user_profile.lifecycle import ProfileCapsuleLifecycle
    from ....application.user_profile.login_session import authenticate_profile_for_invocation
    from ....domain.calculations.registry.authority import bundled_indexed_authority

    bucket_id = ensure_profile()
    ProfileCapsuleLifecycle().select(bucket_id)
    with bundled_indexed_authority().operation():
        _profile_create_context, profile_decode_context = profile_authority_contexts()
        authenticate_profile_for_invocation(
            name=bucket_id, passphrase_callback=passphrase, profile_decode_context=profile_decode_context
        )
    return bucket_id


__all__ = [
    "CREDENTIAL_ENV_VAR",
    "PROFILE_LABEL",
    "STATE_DIR",
    "WORKSPACE_ENV_VAR",
    "ensure_profile",
    "ensure_session",
    "harness_storage",
    "passphrase",
    "recovery_enrollment_attempt",
    "registration_attempt",
    "workspace",
]
