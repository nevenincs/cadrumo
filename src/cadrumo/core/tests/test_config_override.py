"""Focused tests for the Settings override seam.

The override mechanism is the foundation that lets call sites stop
reading os.environ directly. These tests pin the four behavioural
guarantees the helper provides:

- Scalar overrides take effect inside the with-block.
- The prior Settings value is restored on normal exit.
- The prior Settings value is restored on exception.
- A malformed override fails at entry with the same Pydantic
  ValidationError shape callers get from constructing Settings
  directly.

Tests construct real Settings instances and exercise the real
ContextVar; no mocks, no fakes, no monkeypatch of the override seam
itself.
"""

from __future__ import annotations

import os
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from ...tests.env_scope import isolated_aeat_env
from ..config import (
    Settings,
    load_settings,
    override_settings,
    reset_settings_cache,
    settings_for_profile_at_root,
    settings_override,
    settings_override_fields,
)
from ..config_support import coerce_output_language_setting
from ..external_constants import OutputLanguage

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


@pytest.fixture(autouse=True)
def unoverridden_settings(tmp_path: Path) -> Iterator[None]:
    """Exercise unset category settings independently of the runner's explicit paths."""
    with isolated_aeat_env(CADRUMO_STORAGE_ROOT=str(tmp_path / "state")):
        token = settings_override.set(Settings(cadrumo_profile_kdf_measure_calibration=False))
        try:
            yield
        finally:
            settings_override.reset(token)


# Synthetic in-test path prefix. Never written or read on disk; the
# tests only assert how the override helper carries Path values through
# pydantic validation. Using a sentinel keeps Bandit B108 (probable
# insecure /tmp usage) quiet for this pure-data flow.
_NONEXISTENT_PATH_PREFIX = "non-existent-sentinel"


def test_public_output_language_coercer_normalises_only_supported_catalogue_codes() -> None:
    """The configuration module is the one coercion boundary for language codes."""
    assert coerce_output_language_setting(" EN ") is OutputLanguage.EN
    assert coerce_output_language_setting("hu") is OutputLanguage.HU
    assert coerce_output_language_setting("xx") is None


def _expected_path(*parts: str) -> Path:
    """Return a sentinel path normalised the way the Settings path
    validator normalises every configured path (drive-anchored,
    resolved), so assertions stay portable across POSIX and Windows."""

    return (load_settings().cadrumo_storage_root / _NONEXISTENT_PATH_PREFIX / Path(*parts)).resolve()


def test_override_settings_swaps_scalar_field_inside_block() -> None:
    baseline_dump_dir = load_settings().cadrumo_wallet_diagnostic_dump_dir

    target = Path(_NONEXISTENT_PATH_PREFIX, "aeat-test-dump")
    expected = _expected_path("aeat-test-dump")
    with override_settings(cadrumo_wallet_diagnostic_dump_dir=target) as overridden:
        assert overridden.cadrumo_wallet_diagnostic_dump_dir == expected
        # load_settings inside the block returns the same overridden
        # instance — the ContextVar is honoured, not bypassed.
        assert load_settings().cadrumo_wallet_diagnostic_dump_dir == expected
    assert load_settings().cadrumo_wallet_diagnostic_dump_dir == baseline_dump_dir


def test_override_settings_restores_prior_value_on_exception() -> None:
    """A user-raised exception inside the block must not leak the override."""

    baseline_dump_dir = load_settings().cadrumo_wallet_diagnostic_dump_dir

    scratch = Path(_NONEXISTENT_PATH_PREFIX, "scratch")
    with (
        pytest.raises(RuntimeError, match="planned-failure"),
        override_settings(cadrumo_wallet_diagnostic_dump_dir=scratch),
    ):
        assert load_settings().cadrumo_wallet_diagnostic_dump_dir == _expected_path("scratch")
        raise RuntimeError("planned-failure")

    # The finally branch of the context manager restored the prior
    # ContextVar value despite the exception.
    assert load_settings().cadrumo_wallet_diagnostic_dump_dir == baseline_dump_dir


def test_override_settings_rejects_malformed_override_at_entry() -> None:
    """An override that fails Pydantic validation raises before the
    ContextVar is set, so the prior value survives unchanged."""

    baseline_dump_dir = load_settings().cadrumo_wallet_diagnostic_dump_dir

    with pytest.raises(ValidationError), override_settings(cadrumo_cert_warn_days=-1):  # gt=0 constraint
        pytest.fail("the with-block must not execute when override is invalid")

    assert load_settings().cadrumo_wallet_diagnostic_dump_dir == baseline_dump_dir


def test_override_settings_nested_blocks_compose_lifo() -> None:
    """Nested overrides apply in LIFO order — the inner override wins,
    and exiting the inner block restores the outer override (not the
    pre-outer baseline)."""

    baseline_dump_dir = load_settings().cadrumo_wallet_diagnostic_dump_dir

    outer_path = Path(_NONEXISTENT_PATH_PREFIX, "outer")
    inner_path = Path(_NONEXISTENT_PATH_PREFIX, "inner")

    with override_settings(cadrumo_wallet_diagnostic_dump_dir=outer_path):
        assert load_settings().cadrumo_wallet_diagnostic_dump_dir == _expected_path("outer")
        with override_settings(cadrumo_wallet_diagnostic_dump_dir=inner_path):
            assert load_settings().cadrumo_wallet_diagnostic_dump_dir == _expected_path("inner")
        # The inner block exited; the outer override is observable
        # again, not the pre-outer baseline.
        assert load_settings().cadrumo_wallet_diagnostic_dump_dir == _expected_path("outer")

    assert load_settings().cadrumo_wallet_diagnostic_dump_dir == baseline_dump_dir


def test_override_settings_preserves_explicit_fields_set_signal() -> None:
    """Call sites that distinguish "operator set this explicitly" from
    "default flowed through" rely on ``model_fields_set``. The override
    helper must report ONLY the override keys plus whatever the source
    instance already had explicit, not every field that flowed through
    the merged dict."""

    baseline = load_settings()
    baseline_explicit = set(baseline.model_fields_set)
    assert "cadrumo_wallet_diagnostic_dump_dir" not in baseline_explicit

    with override_settings(cadrumo_wallet_diagnostic_dump_dir=Path(f"{_NONEXISTENT_PATH_PREFIX}/explicit")):
        overridden = load_settings()
        # The override key is now in the explicit set.
        assert "cadrumo_wallet_diagnostic_dump_dir" in overridden.model_fields_set
        # Defaults that were not overridden remain NOT in the explicit
        # set — operator did not touch them in this override block. The
        # ambient environment decides which fields start explicit, so the
        # untouched fields are taken from the baseline rather than named.
        untouched = set(type(baseline).model_fields) - baseline_explicit - {"cadrumo_wallet_diagnostic_dump_dir"}
        assert untouched, "the baseline marks every field explicit, so nothing here is checked"
        assert overridden.model_fields_set == baseline_explicit | {"cadrumo_wallet_diagnostic_dump_dir"}


def test_override_field_provenance_tracks_nested_scopes_and_restores_on_error() -> None:
    """Inherited settings are not mistaken for fields an override actually changed."""
    baseline = settings_override_fields.get()
    with override_settings(cadrumo_profile_kdf_measure_calibration=False):
        outer = settings_override_fields.get()
        assert outer == baseline | {"cadrumo_profile_kdf_measure_calibration"}
        with pytest.raises(RuntimeError, match="probe"), override_settings(cadrumo_output_language="en"):
            assert settings_override_fields.get() == outer | {"cadrumo_output_language"}
            raise RuntimeError("probe")
        assert settings_override_fields.get() == outer
    assert settings_override_fields.get() == baseline


@contextmanager
def _absent_env_var(name: str) -> Generator[None]:
    """Remove ``name`` from the process environment for the scope, then restore it.

    A local context manager rather than the pytest ``monkeypatch`` fixture, per
    this package's no-monkeypatch discipline.

    ``_constructed_settings`` is lru_cached, so settings built earlier in this
    process would answer from before the removal and the variable would look
    inert; the cache is dropped on both edges. ``override_settings`` is
    deliberately NOT used to establish the absence — it would prove the
    override mechanism, which is the very thing under test, instead of the
    ambient state the assertions read.
    """
    previous = os.environ.get(name)
    os.environ.pop(name, None)
    reset_settings_cache()
    try:
        yield
    finally:
        if previous is not None:
            os.environ[name] = previous
        reset_settings_cache()


def test_override_settings_carries_secretstr_through_validation() -> None:
    """The master-key passphrase override travels as a real SecretStr —
    Pydantic accepts a bare string and coerces; the override path must
    produce the same shape callers get from .env.

    The absent-passphrase baseline is established rather than assumed. The
    pytest harness bridges the operator's local ``env/.env`` into the process
    environment so integration paths see real configuration, and that file
    carries a real ``CADRUMO_SECRET_PASSPHRASE`` on a developer machine.

    Removing the variable is necessary but NOT sufficient, which is what this
    test used to get wrong. ``conftest`` wraps the whole session in an outermost
    ``override_settings`` for the KDF calibration flag, and that snapshots the
    environment ONCE at session start. From then on ``load_settings`` answers
    from the snapshot, so a later ``os.environ.pop`` plus a cache clear cannot
    reach it and the baseline still carried the developer's passphrase.

    The baseline is therefore read from a directly constructed ``Settings``,
    which consults the live environment and no context-local override. That
    keeps the absence ambient rather than asserted through the very mechanism
    under test, which is what the round-trip below exercises.
    """

    with _absent_env_var("CADRUMO_SECRET_PASSPHRASE"):
        _assert_secretstr_override_round_trip()


def _assert_secretstr_override_round_trip() -> None:
    """Assert the override installs a real SecretStr and restores absence."""
    assert Settings().cadrumo_secret_passphrase is None, (
        "the environment still supplies a passphrase, so the absent baseline is not established"
    )

    with override_settings(cadrumo_secret_passphrase=SecretStr("test-pass")):
        overridden = load_settings()
        assert overridden.cadrumo_secret_passphrase is not None
        assert overridden.cadrumo_secret_passphrase.get_secret_value() == "test-pass"

    assert Settings().cadrumo_secret_passphrase is None


def test_an_override_that_restates_held_values_changes_only_what_is_explicit() -> None:
    """Restating a value validates nothing anew, and still marks the field explicit.

    Reads of a profile override its own id around every load; the restated
    block must answer exactly as a validated one would.
    """
    baseline = load_settings()
    held = baseline.cadrumo_file_lock_timeout_s
    assert "cadrumo_file_lock_timeout_s" not in baseline.model_fields_set

    with override_settings(cadrumo_file_lock_timeout_s=held) as restated:
        assert restated is load_settings() and restated is not baseline
        assert restated.model_dump() == baseline.model_dump()
        assert restated.model_fields_set == baseline.model_fields_set | {"cadrumo_file_lock_timeout_s"}
        assert "cadrumo_file_lock_timeout_s" in settings_override_fields.get()
    assert load_settings().model_fields_set == baseline.model_fields_set

    # A value of another type is not a restatement: it goes through validation, which coerces it.
    with override_settings(cadrumo_file_lock_timeout_s=str(held)) as coerced:
        assert coerced.cadrumo_file_lock_timeout_s == held
    with pytest.raises(ValidationError), override_settings(cadrumo_file_lock_timeout_s="not a number"):
        pytest.fail("a malformed override must be refused at entry")


def test_settings_for_a_named_root_and_profile_are_held_until_the_cache_is_reset(tmp_path: Path) -> None:
    bucket_id = "11111111-1111-4111-8111-111111111111"
    held = settings_for_profile_at_root(tmp_path, bucket_id)
    assert held == Settings(cadrumo_storage_root=tmp_path, cadrumo_active_profile=bucket_id)
    assert settings_for_profile_at_root(tmp_path, bucket_id) is held
    assert settings_for_profile_at_root(tmp_path / "other", bucket_id) is not held
    reset_settings_cache()
    assert settings_for_profile_at_root(tmp_path, bucket_id) is not held
