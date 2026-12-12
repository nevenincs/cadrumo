"""Shared subprocess transport support for machine-secret channel integration tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from textwrap import dedent
from typing import Any, Literal
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.tests.password_only_profile import (
    FIXTURE_PROFILE_INPUT,
    register_password_only_profile,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import reap_profile_session_keys
from cadrumo.core.config import load_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_location
from cadrumo.tests.audited_process import WindowsStartupInfo, run_audited_process
from cadrumo.tests.inventory import SRC_CADRUMO
from cadrumo.tests.subprocess_cli import as_text_completed_process, subprocess_cli_env
from cadrumo_runtime.host.tests.frontend.cli.config.tests.isolated_storage_fixture import native_profile_view_server

NEW_PROFILE_INPUT = "s13-new-profile-passphrase-that-must-never-escape"
CERTIFICATE_INPUT = "s13-certificate-passphrase-that-must-never-escape"
REFUSAL_INPUT = "s14-refusal-secret-that-must-never-escape"
OVERSIZE_INPUT = "s14-oversize-secret-that-must-never-escape"
_ALL_SECRETS = (FIXTURE_PROFILE_INPUT, NEW_PROFILE_INPUT, CERTIFICATE_INPUT, REFUSAL_INPUT)


def bootstrap_interpreter() -> str:
    """Return the base CPython executable that inherits allowlisted HANDLEs."""
    candidate = getattr(sys, "_base_executable", None)
    if not isinstance(candidate, str) or not candidate:
        raise RuntimeError("the base CPython executable is unavailable")
    resolved = Path(candidate).resolve(strict=True)
    if resolved.name.lower() not in {"python.exe", "pythonw.exe"}:
        raise RuntimeError("the base CPython executable is invalid")
    return str(resolved)


PROMPTS = (
    "profile passphrase:",
    "current profile passphrase:",
    "new profile passphrase:",
    "confirm new profile passphrase:",
    "pkcs#12 passphrase (input hidden):",
    "recovery code:",
)


def base_interpreter_pythonpath() -> str:
    """Preserve the active environment's imports without launching its stub."""
    return os.pathsep.join(entry for entry in sys.path if entry)


_DURABLE_SNAPSHOT_SOURCE = dedent(
    """
    def durable_snapshot(root):
        # SQLite's shared-memory WAL index is rewritten by plain reads and
        # rebuilt from the WAL on open; it is coordination, not durable state.
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
            and "log" not in path.name.lower()
            and not path.name.endswith("-shm")
        }

    def descriptor_identity(descriptor):
        # A closed number is reused by the next open in the same process, so
        # "still open" means the number still names the file it named before.
        try:
            opened = os.fstat(descriptor)
        except OSError:
            return None
        return (opened.st_dev, opened.st_ino, opened.st_mode & 0o170000)
    """
)


HARNESS = (
    dedent(
        """
    import json
    import os
    import sys
    from contextlib import ExitStack

    from cadrumo.adapters.persistence.storage.profile_persistence_composition import composed_profile_persistence_ports
    from cadrumo.core import config as config_module
    from cadrumo.core.config import Settings
    from cadrumo.core.logging import defer_logging_configuration, resume_logging_configuration
    """
    )
    + _DURABLE_SNAPSHOT_SOURCE
    + dedent(
        """
    payload = json.loads(sys.argv[1])
    settings = Settings(_env_file=None, **payload["settings"])
    composition = ExitStack()
    composition.enter_context(composed_profile_persistence_ports())
    token = config_module.settings_override.set(settings)
    exit_code = 0
    try:
        if payload.get("preauthenticate_label") is not None:
            from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
            from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
            with bundled_indexed_authority().operation() as operation:
                authenticate_profile_for_invocation(
                    name=payload["preauthenticate_label"],
                    passphrase_callback=lambda: payload["preauthenticate_secret"],
                    profile_decode_context=operation.profile_decode_context(),
                )
        before_dispatch = durable_snapshot(settings.cadrumo_storage_root)
        asserted_closed = {
            descriptor: descriptor_identity(descriptor) for descriptor in payload.get("assert_closed_descriptors", [])
        }
        sys.argv = [payload.get("program", "aeat"), *sys.argv[2:]]
        defer_logging_configuration()
        try:
            try:
                if payload.get("program", "aeat") == "cadrumo-runtime":
                    from cadrumo_runtime.commands.main import main
                    exit_code = main()
                else:
                    from cadrumo_runtime.host.frontend.cli.bootstrap import main
                    main()
            except SystemExit as exc:
                exit_code = int(exc.code or 0)
        finally:
            resume_logging_configuration()
        if payload.get("assert_stdin_unread"):
            remaining = sys.stdin.buffer.read().decode("utf-8")
            if remaining == payload["assert_unread_payload"]:
                print("S14_STDIN_UNREAD", file=sys.stderr)
            else:
                print("S14_STDIN_CONSUMED", file=sys.stderr)
                exit_code = exit_code or 96
        for descriptor in payload.get("assert_unread_descriptors", []):
            remaining = os.read(descriptor, 8192).decode("utf-8")
            if remaining == payload["assert_unread_payload"]:
                print("S14_DESCRIPTOR_UNREAD", file=sys.stderr)
            else:
                print("S14_DESCRIPTOR_CONSUMED", file=sys.stderr)
                exit_code = exit_code or 96
            os.close(descriptor)
        for descriptor, identity in asserted_closed.items():
            if descriptor_identity(descriptor) != identity:
                print("S13_DESCRIPTOR_CLOSED", file=sys.stderr)
            else:
                print("S13_DESCRIPTOR_OPEN", file=sys.stderr)
                exit_code = exit_code or 97
        if payload.get("assert_dispatch_state_unchanged"):
            after_dispatch = durable_snapshot(settings.cadrumo_storage_root)
            if after_dispatch == before_dispatch:
                print("S14_STATE_UNCHANGED", file=sys.stderr)
            else:
                changed = sorted(
                    path
                    for path in set(before_dispatch) | set(after_dispatch)
                    if before_dispatch.get(path) != after_dispatch.get(path)
                )
                print("S14_STATE_CHANGED", changed, file=sys.stderr)
                exit_code = exit_code or 98
    finally:
        try:
            config_module.settings_override.reset(token)
        finally:
            composition.__exit__(None, None, None)
    raise SystemExit(exit_code)
        """
    )
)

WINDOWS_HANDLE_HARNESS = (
    dedent(
        """
    import json
    import os
    import site
    import sys
    from contextlib import ExitStack

    # PYTHONPATH carries the environment's site-packages but not its .pth
    # start-up hooks, among them pywin32's, which puts its DLL directory on the
    # loader path; the environment's own interpreter would have run them.
    for site_directory in [entry for entry in sys.path if os.path.basename(entry).lower() == "site-packages"]:
        site.addsitedir(site_directory)

    from cadrumo.adapters.persistence.storage.profile_persistence_composition import composed_profile_persistence_ports
    from cadrumo.core import config as config_module
    from cadrumo.core.config import Settings
    from cadrumo.core.logging import defer_logging_configuration, resume_logging_configuration
    from cadrumo_client.commands.windows_secret_channels import prepare_windows_secret_argv
    """
    )
    + _DURABLE_SNAPSHOT_SOURCE
    + dedent(
        """
    payload = json.loads(sys.argv[1])
    settings = Settings(_env_file=None, **payload["settings"])
    composition = ExitStack()
    composition.enter_context(composed_profile_persistence_ports())
    argv, opened_descriptors = prepare_windows_secret_argv(
        program=payload.get("program", "aeat"),
        profile_handle=payload.get("profile_handle"),
        secrets_handle=payload.get("secrets_handle"),
        recovery_handoff_handle=payload.get("recovery_handoff_handle"),
        recovery_verification_handle=payload.get("recovery_verification_handle"),
        command=sys.argv[2:],
    )
    descriptors = list(opened_descriptors)
    token = config_module.settings_override.set(settings)
    exit_code = 0
    try:
        if payload.get("preauthenticate_label") is not None:
            from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
            from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
            with bundled_indexed_authority().operation() as operation:
                authenticate_profile_for_invocation(
                    name=payload["preauthenticate_label"],
                    passphrase_callback=lambda: payload["preauthenticate_secret"],
                    profile_decode_context=operation.profile_decode_context(),
                )
        before_dispatch = durable_snapshot(settings.cadrumo_storage_root)
        identities = {descriptor: descriptor_identity(descriptor) for descriptor in descriptors}
        sys.argv[:] = argv
        defer_logging_configuration()
        try:
            try:
                if payload.get("program", "aeat") == "cadrumo-runtime":
                    from cadrumo_runtime.commands.main import main
                    exit_code = main()
                else:
                    from cadrumo_runtime.host.frontend.cli.bootstrap import main
                    main()
            except SystemExit as exc:
                exit_code = int(exc.code or 0)
        finally:
            resume_logging_configuration()
        if payload.get("assert_stdin_unread"):
            remaining = sys.stdin.buffer.read().decode("utf-8")
            if remaining == payload["assert_unread_payload"]:
                print("S14_STDIN_UNREAD", file=sys.stderr)
            else:
                print("S14_STDIN_CONSUMED", file=sys.stderr)
                exit_code = exit_code or 96
        if payload.get("assert_descriptors_unread"):
            for descriptor in descriptors:
                remaining = os.read(descriptor, 8192).decode("utf-8")
                if remaining == payload["assert_unread_payload"]:
                    print("S14_DESCRIPTOR_UNREAD", file=sys.stderr)
                else:
                    print("S14_DESCRIPTOR_CONSUMED", file=sys.stderr)
                    exit_code = exit_code or 96
                os.close(descriptor)
            descriptors.clear()
        for descriptor in descriptors:
            if descriptor_identity(descriptor) != identities[descriptor]:
                print("S13_DESCRIPTOR_CLOSED", file=sys.stderr)
            else:
                print("S13_DESCRIPTOR_OPEN", file=sys.stderr)
                exit_code = exit_code or 97
        if payload.get("assert_dispatch_state_unchanged"):
            after_dispatch = durable_snapshot(settings.cadrumo_storage_root)
            if after_dispatch == before_dispatch:
                print("S14_STATE_UNCHANGED", file=sys.stderr)
            else:
                changed = sorted(
                    path
                    for path in set(before_dispatch) | set(after_dispatch)
                    if before_dispatch.get(path) != after_dispatch.get(path)
                )
                print("S14_STATE_CHANGED", changed, file=sys.stderr)
                exit_code = exit_code or 98
    finally:
        try:
            config_module.settings_override.reset(token)
        finally:
            composition.__exit__(None, None, None)
    raise SystemExit(exit_code)
        """
    )
)


def machine_secret_channels_settings(
    storage_root: Path, *, output_language: OutputLanguage = OutputLanguage.EN
) -> dict[str, object]:
    authority_root = load_settings().cadrumo_authority_root
    return {
        "cadrumo_authority_root": None if authority_root is None else str(authority_root),
        "cadrumo_storage_root": str(storage_root),
        "cadrumo_output_language": output_language.value,
    }


@contextmanager
def _payload_channels(inherited_payloads: Sequence[str | bytes]) -> Generator[list[int]]:
    """Expose readable payload descriptors and always close their transport files."""
    readers: list[int] = []
    writers: list[int] = []
    temporary_paths: list[str] = []
    try:
        for payload in inherited_payloads:
            encoded = payload if isinstance(payload, bytes) else payload.encode("utf-8")
            if len(encoded) > 4096:
                reader, path = tempfile.mkstemp(prefix="cadrumo-s14-secret-")
                temporary_paths.append(path)
                os.write(reader, encoded)
                os.lseek(reader, 0, os.SEEK_SET)
                readers.append(reader)
                continue
            reader, writer = os.pipe()
            readers.append(reader)
            writers.append(writer)
            os.write(writer, encoded)
            os.close(writer)
            writers.remove(writer)
        yield readers
    finally:
        for descriptor in (*readers, *writers):
            with suppress(OSError):
                os.close(descriptor)
        for path in temporary_paths:
            with suppress(OSError):
                os.unlink(path)


def _render_fd_args(args: Sequence[str], readers: Sequence[int]) -> list[str]:
    """Replace test-owned descriptor placeholders with child-visible descriptors."""
    return [
        str(readers[int(value[4:-1])]) if value.startswith("{fd:") and value.endswith("}") else value for value in args
    ]


def _windows_command_and_handles(
    args: Sequence[str],
    readers: Sequence[int],
) -> tuple[list[str], list[int], int | None, int | None]:
    """Translate secret descriptor placeholders into the Windows HANDLE allowlist.

    The ``sys.platform == "win32"`` block, rather than the caller's guard, is
    what establishes the platform for :mod:`msvcrt` below: it is the only guard
    shape every checker this project runs narrows on.
    """
    if sys.platform == "win32":
        import msvcrt

        command: list[str] = []
        profile_handle: int | None = None
        secrets_handle: int | None = None
        index = 0
        while index < len(args):
            value = args[index]
            if value in {"--profile-secrets-fd", "--secrets-fd"}:
                placeholder = args[index + 1]
                descriptor_index = int(placeholder[4:-1])
                handle = msvcrt.get_osfhandle(readers[descriptor_index])
                if value == "--profile-secrets-fd":
                    profile_handle = handle
                else:
                    secrets_handle = handle
                index += 2
                continue
            command.append(value)
            index += 1
        handles = [msvcrt.get_osfhandle(reader) for reader in readers]
        return command, handles, profile_handle, secrets_handle
    raise RuntimeError("Windows HANDLE transport requested on a non-Windows host")


def _windows_startup(handles: Sequence[int]) -> WindowsStartupInfo:
    """Make each payload HANDLE inheritable through an explicit startup allowlist."""
    if sys.platform == "win32":
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {"handle_list": list(handles)}
        return startup
    raise RuntimeError("Windows HANDLE transport requested on a non-Windows host")


def run(
    storage_root: Path,
    args: Sequence[str],
    *,
    program: Literal["aeat", "cadrumo-runtime"] = "aeat",
    stdin: str | None = None,
    inherited_payloads: Sequence[str | bytes] = (),
    assert_closed_index: int | None = None,
    assert_closed_indices: Sequence[int] = (),
    assert_closed_fd_zero: bool = False,
    hostile_env: dict[str, str] | None = None,
    preauthenticate_label: str | None = None,
    assert_dispatch_state_unchanged: bool = False,
    output_language: OutputLanguage = OutputLanguage.EN,
    assert_unread_indices: Sequence[int] = (),
    assert_stdin_unread: bool = False,
    unread_payload: str = REFUSAL_INPUT,
) -> subprocess.CompletedProcess[str]:
    """Run the real CLI, mapping payload pipes to argv ``{fd}`` tokens."""
    if inherited_payloads and os.name == "nt":
        return _run_windows_handles(
            storage_root,
            args,
            program=program,
            stdin=stdin,
            inherited_payloads=inherited_payloads,
            hostile_env=hostile_env,
            preauthenticate_label=preauthenticate_label,
            assert_dispatch_state_unchanged=assert_dispatch_state_unchanged,
            output_language=output_language,
            assert_descriptors_unread=bool(assert_unread_indices),
            assert_stdin_unread=assert_stdin_unread,
            unread_payload=unread_payload,
        )
    with _payload_channels(inherited_payloads) as readers:
        rendered_args = _render_fd_args(args, readers)
        payload = {
            "settings": machine_secret_channels_settings(storage_root, output_language=output_language),
            "program": program,
            "assert_closed_descriptors": [
                *(() if assert_closed_index is None else (readers[assert_closed_index],)),
                *(readers[index] for index in assert_closed_indices),
                *((0,) if assert_closed_fd_zero else ()),
            ],
            "preauthenticate_label": preauthenticate_label,
            "preauthenticate_secret": FIXTURE_PROFILE_INPUT if preauthenticate_label is not None else None,
            "assert_dispatch_state_unchanged": assert_dispatch_state_unchanged,
            "assert_unread_descriptors": [readers[index] for index in assert_unread_indices],
            "assert_stdin_unread": assert_stdin_unread,
            "assert_unread_payload": unread_payload,
        }
        return as_text_completed_process(
            run_audited_process(
                [sys.executable, "-c", HARNESS, json.dumps(payload), *rendered_args],
                cwd=SRC_CADRUMO,
                env=subprocess_cli_env(
                    strip_prefixes=("AEAT_", "CADRUMO_", "PYTEST_"),
                    extra={
                        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
                        **(hostile_env or {}),
                    },
                ),
                input=stdin,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                check=False,
                timeout=None,
                pass_fds=tuple(readers),
            ),
        )


def _run_windows_handles(
    storage_root: Path,
    args: Sequence[str],
    *,
    program: Literal["aeat", "cadrumo-runtime"],
    stdin: str | None,
    inherited_payloads: Sequence[str | bytes],
    hostile_env: dict[str, str] | None,
    preauthenticate_label: str | None,
    assert_dispatch_state_unchanged: bool,
    output_language: OutputLanguage,
    assert_descriptors_unread: bool,
    assert_stdin_unread: bool,
    unread_payload: str,
) -> subprocess.CompletedProcess[str]:
    """Run the shipped bootstrap with an explicit STARTUPINFOEX HANDLE allowlist."""
    if sys.platform != "win32":
        raise RuntimeError("Windows HANDLE transport requested on a non-Windows host")
    with _payload_channels(inherited_payloads) as readers:
        command, handles, profile_handle, secrets_handle = _windows_command_and_handles(args, readers)
        startup = _windows_startup(handles)
        payload = {
            "settings": machine_secret_channels_settings(storage_root, output_language=output_language),
            "program": program,
            "profile_handle": profile_handle,
            "secrets_handle": secrets_handle,
            "preauthenticate_label": preauthenticate_label,
            "preauthenticate_secret": FIXTURE_PROFILE_INPUT if preauthenticate_label is not None else None,
            "assert_dispatch_state_unchanged": assert_dispatch_state_unchanged,
            "assert_descriptors_unread": assert_descriptors_unread,
            "assert_stdin_unread": assert_stdin_unread,
            "assert_unread_payload": unread_payload,
        }
        return as_text_completed_process(
            run_audited_process(
                [
                    bootstrap_interpreter(),
                    "-c",
                    WINDOWS_HANDLE_HARNESS,
                    json.dumps(payload),
                    *command,
                ],
                cwd=SRC_CADRUMO,
                env=subprocess_cli_env(
                    strip_prefixes=("AEAT_", "CADRUMO_", "PYTEST_"),
                    extra={
                        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
                        "PYTHONPATH": base_interpreter_pythonpath(),
                        **(hostile_env or {}),
                    },
                ),
                input=stdin,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                check=False,
                timeout=None,
                close_fds=True,
                startupinfo=startup,
            ),
        )


def machine_secret_channels_combined(result: subprocess.CompletedProcess[str]) -> str:
    return f"{result.stdout}\n{result.stderr}"


def storage_snapshot(root: Path) -> dict[str, bytes]:
    """Capture every durable custody artifact except diagnostic logs.

    Any process that reads the tax authority may leave its per-user admission
    receipt in a provisioned cache; the receipt names the authority file and
    no profile, so it is no custody artifact.
    """
    if not root.exists():
        return {}
    receipts = root / storage_location(StorageCategory.AUTHORITY_ADMISSION_RECEIPTS).relative_path()
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
        and "log" not in path.name.lower()
        and not path.is_relative_to(receipts)
        and not _is_diagnostic(root, path)
    }


def _is_diagnostic(root: Path, path: Path) -> bool:
    """Whether ``path`` sits in the diagnostic log directory, whatever it is named.

    A worker leaves a stall-dump file there for as long as it runs; it records
    stack frames, not custody.
    """
    return path.is_relative_to(root / storage_location(StorageCategory.LOGS).relative_path())


def _assert_no_prompts(combined: str) -> None:
    """Ensure machine-secret subprocesses never fall back to interactive prompts."""
    assert not any(prompt in combined.lower() for prompt in PROMPTS)


def _assert_no_secrets(combined: str, extra_secrets: Sequence[str]) -> None:
    """Ensure known and test-planted secrets never reach the captured output."""
    for secret in (*_ALL_SECRETS, *extra_secrets):
        assert secret not in combined


#: How long a file the scan reads may stay locked: a log writer holds its lock for one append.
_LOCKED_READ_SECONDS = 5.0


def _persisted_text(path: Path) -> str | None:
    """The file's text, or ``None`` when it was removed after the scan listed it.

    The hosted runtime keeps writing while the scan walks the root. Each log
    append holds a byte lock on the log's ``.lock`` sidecar, and Windows
    refuses a read across a locked byte, so a refused read is retried until
    the lock is released; a read still refused at the deadline fails the test.
    A worker removes its own stall-dump file when it stops, so a file listed
    and then gone was not persisted.
    """
    deadline = time.monotonic() + _LOCKED_READ_SECONDS
    while True:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return None
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def _assert_secret_free_logs(root: Path, secrets: Sequence[str]) -> None:
    """Ensure diagnostic logs do not persist any machine-secret payload."""
    for path in root.rglob("*") if root.exists() else ():
        if path.is_file() and ("log" in path.name.lower() or _is_diagnostic(root, path)):
            contents = _persisted_text(path)
            if contents is None:
                continue
            for secret in secrets:
                assert secret not in contents


def _assert_refusal_envelope(result: subprocess.CompletedProcess[str], combined: str) -> None:
    """Validate the single typed JSON refusal envelope and its message shape."""
    envelope_lines = [
        line for stream in (result.stdout, result.stderr) for line in stream.splitlines() if line.startswith("{")
    ]
    assert len(envelope_lines) == 1, combined
    envelope = json.loads(envelope_lines[0])
    assert envelope["status"] == "error"
    assert isinstance(envelope["error"], dict)
    assert isinstance(envelope["error"].get("message"), str)


def assert_refused(
    result: subprocess.CompletedProcess[str],
    root: Path,
    *,
    before: dict[str, bytes] | None = None,
    extra_secrets: Sequence[str] = (),
) -> str:
    combined = machine_secret_channels_combined(result)
    assert result.returncode == 2, combined
    _assert_refusal_envelope(result, combined)
    _assert_no_prompts(combined)
    secrets = (*_ALL_SECRETS, *extra_secrets)
    _assert_no_secrets(combined, extra_secrets)
    _assert_secret_free_logs(root, secrets)
    if before is not None:
        after = storage_snapshot(root)
        changed_paths = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
        assert after == before, f"durable storage changed: {changed_paths}"
    return combined


def assert_success(
    result: subprocess.CompletedProcess[str],
    storage_root: Path,
    *,
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    combined = machine_secret_channels_combined(result)
    assert result.returncode == 0, combined
    _assert_no_prompts(combined)
    secrets = (*_ALL_SECRETS, *extra_secrets)
    _assert_no_secrets(combined, extra_secrets)
    _assert_secret_free_logs(storage_root, secrets)
    document = json.loads(result.stdout)
    assert isinstance(document, dict)
    return document


def seed_certificate_source_for_refusal(storage_root: Path, *, profile_label: str, name: str) -> None:
    """Prepare real encrypted target state and settle its password custody before a refusal snapshot."""
    from cadrumo.adapters.persistence.storage.custody.tests.portable_password_custody import portable_password_custody
    from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
    from cadrumo.application.auth.certificate_sources import list_certificate_sources, register_certificate_source
    from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
    from cadrumo.application.workflow.persistence import workflow_state_repository
    from cadrumo.core.config import override_settings
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

    certificate_path = storage_root / "s13-certificate.p12"
    certificate_path.write_bytes(b"registered source placeholder")
    with (
        override_settings(cadrumo_storage_root=storage_root),
        bundled_indexed_authority().operation() as operation,
        portable_password_custody(),
    ):
        try:
            authenticate_profile_for_invocation(
                name=profile_label,
                passphrase_callback=lambda: FIXTURE_PROFILE_INPUT,
                profile_decode_context=operation.profile_decode_context(),
            )
            repository = workflow_state_repository()
            repository.save(
                register_certificate_source(repository.load(), name=name, certificate_path=certificate_path)
            )
            assert any(source.name == name for source in list_certificate_sources(repository.load()))
        finally:
            close_active_bucket_session()


def register_certificate_source(storage_root: Path, *, name: str) -> None:
    certificate_path = storage_root / "s13-certificate.p12"
    certificate_path.write_bytes(b"registered source placeholder")
    result = run(
        storage_root,
        [
            "--format",
            "json",
            "--profile-secrets-stdin",
            "config",
            "auth",
            "certificate",
            "register",
            "--name",
            name,
            "--file",
            str(certificate_path),
        ],
        stdin=json.dumps({"profile_passphrase": FIXTURE_PROFILE_INPUT}),
        program="cadrumo-runtime",
    )
    assert result.returncode == 0, machine_secret_channels_combined(result)


@pytest.fixture
def host_profile_runtime() -> Iterator[Callable[[Path], None]]:
    """Host the native runtime that admits profile authentication for one storage root.

    Profile sign-in and profile-authenticated reads and writes are admitted only
    by the installed runtime, so a subprocess CLI without one refuses as
    unavailable before its secret channel is examined. Callers host it before
    any storage snapshot, because hosting writes the runtime installation record.
    """
    with ExitStack() as hosted:
        yield lambda storage_root: hosted.enter_context(native_profile_view_server(storage_root))


def cleanup_keychain(tmp_path: Path) -> None:
    """Reap test-owned profile session keys after a subprocess scenario."""
    for child in tmp_path.iterdir():
        if child.is_dir():
            reap_profile_session_keys(child)


def restore_material(tmp_path: Path) -> Path:
    """Register a profile in a scratch root and return its committed capsule directory."""
    source = tmp_path / "restore-source"
    outcome = register_password_only_profile(source)
    from cadrumo.adapters.persistence.storage.custody.capsule import load_committed_profile_password_material

    return load_committed_profile_password_material(UUID(outcome.profile_id), root=source).capsule_path


def complete_registered_profile(storage_root: Path, *, flags: Sequence[str]) -> None:
    """Answer every required question and promote the profile, each in its own process."""
    authentication = json.dumps({"profile_passphrase": FIXTURE_PROFILE_INPUT})
    for command in (("edit", "--quiet", *flags), ("complete-setup",)):
        result = run(
            storage_root,
            ["--format", "json", "--profile-secrets-stdin", "config", "profile", *command],
            stdin=authentication,
        )
        assert result.returncode == 0, machine_secret_channels_combined(result)


def machine_secret_channels_envelope(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """Return the one JSON envelope a ``--format json`` run printed, on either stream."""
    with suppress(ValueError):
        document = json.loads(result.stdout)
        if isinstance(document, dict):
            return document
    for line in result.stderr.splitlines():
        if line.startswith("{"):
            document = json.loads(line)
            if isinstance(document, dict):
                return document
    raise AssertionError(f"no JSON envelope in the output:\n{machine_secret_channels_combined(result)}")
