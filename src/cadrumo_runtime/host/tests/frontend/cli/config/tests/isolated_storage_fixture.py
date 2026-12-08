"""Canonical isolated profile-storage fixtures for CLI config tests."""

import json
import sys
from collections.abc import Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from importlib.metadata import version
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from click.testing import Result
from pydantic import TypeAdapter

from cadrumo.adapters.persistence.storage.custody.tests.automation_support import MemoryNativePort
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.user_profile.access_contracts import LoginEligibility, OsLoginContext
from cadrumo.application.user_profile.profile_record_repository import (
    ProfileRecordRepository,
    active_profile_record_session,
)
from cadrumo.core.config import override_settings
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.user_profile.values import UserProfileRecord
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.adapters.tests.profile_worker_support import owner_id
from cadrumo_runtime.adapters.tests.retained_server import RetainedRuntimeTransportServer
from cadrumo_runtime.host.profile_connections import RuntimeProfileConnections
from cadrumo_runtime.host.tests.frontend.cli.cli_runner import invoke_cached_cli

#: The passphrase every profile these fixtures create is protected by.
CREDENTIAL_INPUT = "a-sufficiently-long-operator-passphrase"
_JSON_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])

#: Every flag a natural person with activity income needs before
#: ``complete-setup`` accepts the record.
COMPLETE_NATURAL_PERSON_FLAGS = (
    "--entity-type",
    "natural_person",
    "--tax-id",
    "12345678Z",
    "--name",
    "Ana",
    "--surnames",
    "Gil Ruiz",
    "--fiscal-residency",
    "resident_irpf",
    "--tax-residence-jurisdiction-scope",
    "common_regime",
    "--tax-residence-ccaa",
    "madrid",
    "--irpf-income-categories",
    "actividad_economica",
    "--activity",
    "Consultoria",
    # The censo alta date and the IRPF estimation regime are owed by every
    # natural person with economic activity (LIRPF art. 16.2).
    "--activity-start-date",
    date(filing_year_envelope().horizon, 1, 1).isoformat(),
    "--irpf-estimation-regime",
    "directa_simplificada",
    "--iva-regime",
    "GENERAL",
    "--iva-m303-regime-composition",
    "general",
    "--no-iva-redeme-enrolled",
    "--no-iva-cash-accounting-regime-enrolled",
    "--no-iva-voluntary-sii-enrolled",
    "--no-iva-hydrocarbon-deposit-advance-payment-deduction-entitled",
    "--no-enrollment-large-company",
)


@pytest.fixture
def config_check_backend(tmp_path: Path) -> Iterator[None]:
    """Isolated storage and locale backend for the ``config`` command suites."""

    with (
        override_settings(cadrumo_output_language="en"),
        isolated_profile_storage_root(tmp_path=tmp_path),
    ):
        yield


@pytest.fixture(name="isolated_backend", autouse=True)
def config_check_isolated_backend(config_check_backend: None) -> None:
    """Autouse variant of :func:`config_check_backend` for the ``config`` command suites."""

    return config_check_backend


def declare_operator_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Declare an attached terminal, as the operator's own console would be.

    Every CLI invocation resumes a live sign-in, terminal or not; the terminal
    decides only whether a logon without a keychain may be prompted for the
    password. `config` verbs read the predicate from ``secure_input`` at call
    time while the runtime admission module binds it at import, so each lookup
    site is declared where it is used.
    """
    for owner in ("secure_input", "profile_admission"):
        monkeypatch.setattr(f"cadrumo_client.commands.{owner}.terminal_can_prompt_for_secrets", lambda: True)


@pytest.fixture
def live_cli_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Create one incomplete profile through the real ``create`` verb.

    ``create`` leaves the new profile's session live in this process, so every
    later command in the test authenticates exactly as the operator's own
    session would, and reads records under the same pinned authority the CLI
    uses. Registering through a test-only authority instead binds the record to
    a different generation, which the CLI then refuses to read. The operator's
    terminal is declared for the same reason: the session is the operator's own.
    """
    declare_operator_terminal(monkeypatch)
    overrides = {
        "cadrumo_storage_root": tmp_path / "cadrumo-storage",
        "cadrumo_secret_passphrase": CREDENTIAL_INPUT,
    }
    with override_settings(**overrides):
        created = invoke_cached_cli(
            ("--format", "json", "config", "profile", "create", "Editor", "--quiet", "--secrets-stdin"),
            input=json.dumps({"passphrase": CREDENTIAL_INPUT, "passphrase_confirmation": CREDENTIAL_INPUT}),
        )
        assert created.exit_code == 0, created.output
        try:
            yield
        finally:
            close_active_bucket_session()


class _NativeLogin:
    login_id = "cli-config-test-login"

    # Logout is pushed, as for a Windows desktop session, so nothing is observed on an interval.
    logout_pushed = True

    def observe(self, *, credential_facilities: Availability) -> OsLoginContext:
        return OsLoginContext(
            login_id=self.login_id,
            os_owner_id=owner_id(),
            active=True,
            unattended=LoginEligibility.ELIGIBLE,
            credential_facilities=credential_facilities,
        )


@contextmanager
def _keyring_backend(name: str | None) -> Generator[None]:
    """Apply the declared keychain refusal to the process owning runtime login."""
    if name is None:
        yield
        return
    import keyring
    from keyring.core import load_keyring

    previous = keyring.get_keyring()
    keyring.set_keyring(load_keyring(name))
    try:
        yield
    finally:
        keyring.set_keyring(previous)


@contextmanager
def native_profile_view_server(
    storage_root: Path,
    *,
    allow_unavailable_shutdown: bool = False,
    keychain_backend: str | None = None,
) -> Generator[None]:
    """Host real native profile workers for explicit password-backed CLI reads."""
    if sys.platform != "win32":
        pytest.skip("requires native Windows profile workers")
    storage_root.mkdir(parents=True, exist_ok=True)
    endpoint = WindowsEndpoint(storage_root=storage_root)
    installation(storage_root=storage_root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity)
    stop, boot, native = Event(), uuid4(), MemoryNativePort()
    profiles = RuntimeProfileConnections(
        storage_root=storage_root,
        storage_identity=endpoint.storage_identity,
        runtime_boot_id=boot,
        stop=stop,
        capture_login=lambda _channel: _NativeLogin(),
        secret_store=lambda: native,
    )
    profiles.prepare_registry()
    server = RetainedRuntimeTransportServer(
        endpoint, product_version=version("cadrumo"), stop=stop, profiles=profiles, boot_id=boot
    )
    with _keyring_backend(keychain_backend), ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(server.serve)
        try:
            while not server.ready.wait(0.01):
                if running.done():
                    running.result()
                    pytest.fail("runtime stopped before readiness")
            yield
        finally:
            stop.set()
            try:
                try:
                    running.result()
                except RefusalError as error:
                    if not allow_unavailable_shutdown or error.reason is not RefusalCode.UNAVAILABLE:
                        raise
            finally:
                endpoint.close()


@pytest.fixture
def native_cli_profile_view(live_cli_profile: None, tmp_path: Path) -> Iterator[None]:
    """Opt-in native authority for tests whose assertion is the CLI view itself."""
    with native_profile_view_server(tmp_path / "cadrumo-storage"):
        yield


def profile_cli(*args: str) -> Result:
    """Run one ``config profile`` verb in JSON mode against the live profile.

    Registration mints no receipt, and every profile verb reads or writes through
    the runtime, so each is admitted by the password on the verified secret frame
    for the explicit profile. ``delete`` and ``archive inspect`` take no
    authentication input: delete acts on the label it is given and refuses the
    selected profile while signed in, and inspect reads only the unkeyed archive
    header, so a profile secret is refused there as inapplicable.
    """
    if args and (args[0] == "delete" or args[:2] == ("archive", "inspect")):
        return invoke_cached_cli(("--format", "json", "config", "profile", *args))
    return invoke_cached_cli(
        (
            "--format",
            "json",
            "--profile",
            "Editor",
            "--profile-secrets-stdin",
            "config",
            "profile",
            *args,
        ),
        input=json.dumps({"profile_passphrase": CREDENTIAL_INPUT}),
    )


def profile_view_document() -> dict[str, object]:
    """Return the parsed ``config profile view`` envelope, whatever its exit code."""
    return _JSON_OBJECT.validate_python(json.loads(profile_cli("view").stdout))


def profile_persisted_record() -> UserProfileRecord:
    """Read actual encrypted state for mutation tests without claiming runtime view."""
    session = active_profile_record_session()
    assert session is not None
    return ProfileRecordRepository.for_current_session(
        session.profile_id, profile_decode_context=session.profile_decode_context
    ).load(session.profile_id)


def profile_persisted_facts() -> dict[str, str]:
    """Return the live encrypted record's facts as path/value test evidence."""
    from cadrumo.application.user_profile.projections import record_to_path_values

    return record_to_path_values(profile_persisted_record())


def profile_event_count(event_type: str) -> int:
    """Count the live profile's history events of one type."""
    listed = profile_cli("history")
    assert listed.exit_code == 0, listed.output
    events = json.loads(listed.stdout)["result"]["events"]
    return sum(1 for event in events if event["event_type"] == event_type)


__all__ = [
    "COMPLETE_NATURAL_PERSON_FLAGS",
    "CREDENTIAL_INPUT",
    "config_check_backend",
    "config_check_isolated_backend",
    "declare_operator_terminal",
    "live_cli_profile",
    "native_cli_profile_view",
    "native_profile_view_server",
    "profile_cli",
    "profile_event_count",
    "profile_persisted_facts",
    "profile_persisted_record",
    "profile_view_document",
]
