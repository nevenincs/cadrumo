"""Secure explicit operator-secret input helpers for custody commands.

This module owns the canonical explicit machine-secret behavior:
conflict-before-read selection, bounded strict-JSON parsing, one-shot descriptor closure, and the
strict frozen payload base. It also owns the interactive no-echo prompt used
after a command has established that no explicit channel was selected. No
secret value is accepted as an ``argv`` option, so passphrases and recovery
codes do not appear in the process table or shell history.

Both machine channels read at most :data:`MAX_SECRETS_BYTES` and validate the
parsed object against a strict ``extra="forbid"`` pydantic model whose secret
fields are :class:`~pydantic.SecretStr`, so a missing/extra field refuses and the
values never render in a repr. Parsing rejects a repeated object key at any
nesting depth (see :func:`~cadrumo.core.hashing.reject_duplicate_json_members`) rather than silently
resolving it to its last occurrence, so the strict-parse contract is total: a
collision can never slip past ``extra="forbid"`` by being resolved before
pydantic sees the mapping. This module carries the passphrase channel for the
per-profile custody flows, ``config login`` foremost.

The descriptor channel exists because stdin is a shared, singular resource. A
caller that must also pipe a document, or whose supervisor already owns stdin,
can provide a separate caller-managed descriptor. This boundary claims only a
bounded one-shot local read and local closure; it does not govern the backing
transport, inheritance before dispatch, or immutable decoded strings retained
by the Python runtime. :func:`_read_secrets_fd` closes the local descriptor as
soon as it has been read, including on every refusal path. A second read of the
closed number then fails at the operating system and refuses as unreadable,
rather than returning an empty payload indistinguishable from an intentionally
empty secret.

The descriptor must be inherited from the parent. POSIX callers pass one with
``os.pipe()`` plus ``pass_fds``. On Windows arbitrary descriptors are not
inherited by :mod:`subprocess`; a caller there must inherit the underlying
handle and map it with :func:`msvcrt.open_osfhandle` before naming the resulting
number. That is a real portability cost of this channel and is stated rather
than papered over: ``--secrets-stdin`` remains the portable machine channel.
"""

from __future__ import annotations

import getpass
import json
import os
import stat
import sys
import warnings
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ValidationError

from cadrumo.application.operations.secret_submission import PROTECTED_DOCUMENT_MAX_BYTES
from cadrumo.core.errors.hierarchy import InternalInvariantError
from cadrumo.core.external_constants import UTF_8_ENCODING
from cadrumo.core.hashing import reject_duplicate_json_members
from cadrumo.core.models import STRICT_FROZEN_CONFIG
from cadrumo.core.tty import stdin_is_tty
from cadrumo_client.commands.errors import CliRefusedBoundaryError

if TYPE_CHECKING:
    from io import BufferedIOBase

MACHINE_SECRET_MAX_BYTES = 8192
MAX_SECRETS_BYTES = MACHINE_SECRET_MAX_BYTES
"""Upper bound on a machine-channel secrets payload; a larger read refuses.

A recovery-key + passphrase JSON object is a few hundred bytes; the cap keeps a
malformed or hostile stream from being read unboundedly into memory. Shared by
the stdin and descriptor channels so the two cannot drift into different bounds.
"""

_RESERVED_OUTPUT_DESCRIPTORS = frozenset({1, 2})
"""Descriptors this channel refuses outright: standard output and standard error.

Reading from an output stream is a caller bug rather than a secret channel, and
on a host where those descriptors are attached to a console the read would block
rather than fail. Standard input is deliberately NOT reserved: it is a legitimate
readable descriptor, and refusing it would make ``--secrets-fd 0`` behave
differently from the ``--secrets-stdin`` spelling of the same thing.
"""


class MachineSecretPayload(BaseModel):
    """Canonical strict base for every command-specific machine-secret payload."""

    model_config = STRICT_FROZEN_CONFIG


class MachineSecretChannel(StrEnum):
    """The two explicit machine-secret transport channels."""

    STDIN = "stdin"
    FILE_DESCRIPTOR = "fd"


class ProfileSecretChannel(StrEnum):
    """The distinct root profile-authentication transport channels."""

    STDIN = "stdin"
    FILE_DESCRIPTOR = "fd"


@dataclass(frozen=True, slots=True)
class MachineSecretSelection:
    """A validated channel choice that has not read any secret bytes yet."""

    channel: MachineSecretChannel
    descriptor: int | None = None

    def __post_init__(self) -> None:
        """Keep descriptor state impossible to misinterpret downstream."""
        channel = cast(object, self.channel)
        if not isinstance(channel, MachineSecretChannel):
            raise TypeError("machine-secret selection requires a known channel")
        if self.channel is MachineSecretChannel.STDIN and self.descriptor is not None:
            raise ValueError("stdin machine-secret selection cannot carry a descriptor")
        if self.channel is MachineSecretChannel.FILE_DESCRIPTOR and self.descriptor is None:
            raise ValueError("fd machine-secret selection requires a descriptor")


@dataclass(frozen=True, slots=True)
class ProfileSecretSelection:
    """A validated root profile-secret choice that has not read any bytes."""

    channel: ProfileSecretChannel
    descriptor: int | None = None

    def __post_init__(self) -> None:
        """Keep descriptor state impossible to misinterpret downstream."""
        channel = cast(object, self.channel)
        if not isinstance(channel, ProfileSecretChannel):
            raise TypeError("profile-secret selection requires a known channel")
        if self.channel is ProfileSecretChannel.STDIN and self.descriptor is not None:
            raise ValueError("stdin profile-secret selection cannot carry a descriptor")
        if self.channel is ProfileSecretChannel.FILE_DESCRIPTOR and self.descriptor is None:
            raise ValueError("fd profile-secret selection requires a descriptor")


_STAGED_MACHINE_SECRET_PAYLOADS: ContextVar[dict[type[MachineSecretPayload], MachineSecretPayload] | None] = ContextVar(
    "cadrumo_staged_machine_secret_payloads", default=None
)


def stage_machine_secret_payload(payload: MachineSecretPayload) -> None:
    """Stage one already-validated leaf payload for its handler's canonical read."""
    staged = dict(_STAGED_MACHINE_SECRET_PAYLOADS.get() or {})
    model = type(payload)
    if model in staged:
        raise InternalInvariantError("machine-secret payload model is already staged")
    staged[model] = payload
    _STAGED_MACHINE_SECRET_PAYLOADS.set(staged)


def clear_staged_machine_secret_payloads() -> None:
    """Release any payload references left by an aborted dispatch."""
    _STAGED_MACHINE_SECRET_PAYLOADS.set(None)


def validate_secrets_payload[SecretsModelT: BaseModel](
    raw: bytes | bytearray,
    model: type[SecretsModelT],
    *,
    invalid_json_key: str,
    missing_fields_key: str,
) -> SecretsModelT:
    """Decode and strictly validate one machine-channel secrets payload.

    Shared by both machine channels so the bound, the duplicate-key refusal and
    the strict-model contract cannot drift apart between them; only the refusal
    keys differ, because a message naming the wrong flag sends the operator to a
    channel they did not use.
    """
    # The accepted key set travels with every refusal on this channel. It is
    # the CLI-boundary contract -- a refusal names what it would accept rather
    # than only what it rejected -- and it matters most here: this is the
    # channel a caller with no terminal MUST use, so "not a valid JSON object"
    # left the one operator who cannot be prompted with nothing to correct
    # towards. The names are the model's own declared fields, so they cannot
    # drift from what validation actually accepts. No value is ever included.
    expected_fields = ", ".join(model.model_fields)
    try:
        decoded = raw.decode(UTF_8_ENCODING)
        payload = json.loads(decoded, object_pairs_hook=reject_duplicate_json_members)
    except (ValueError, UnicodeDecodeError) as exc:
        raise CliRefusedBoundaryError(
            translated_message=invalid_json_key,
            context={"expected_fields": expected_fields},
        ) from exc
    if not isinstance(payload, dict):
        raise CliRefusedBoundaryError(
            translated_message=invalid_json_key,
            context={"expected_fields": expected_fields},
        )
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise CliRefusedBoundaryError(
            translated_message=missing_fields_key,
            context={"expected_fields": expected_fields},
        ) from exc


def _read_secrets_stdin[SecretsModelT: BaseModel](
    model: type[SecretsModelT], *, diagnostic_prefix: str = "secrets"
) -> SecretsModelT:
    """Read one bounded strict-JSON object from stdin and validate it against ``model``.

    The payload must be a single JSON object carrying exactly the fields ``model``
    declares (``extra="forbid"``). A payload larger than
    :data:`MAX_SECRETS_BYTES`, invalid UTF-8, non-object JSON, malformed
    JSON, a repeated object key at any nesting depth (see
    :func:`~cadrumo.core.hashing.reject_duplicate_json_members`), or a missing/unexpected field
    refuses with a localised :class:`CliRefusedBoundaryError`; the raw bytes
    are never echoed or logged.
    """
    raw = bytearray(sys.stdin.buffer.read(MAX_SECRETS_BYTES + 1))
    try:
        if len(raw) > MAX_SECRETS_BYTES:
            raise CliRefusedBoundaryError(
                translated_message=f"cli.config.custody.errors.{diagnostic_prefix}_stdin_too_large",
            )
        return validate_secrets_payload(
            raw,
            model,
            invalid_json_key=f"cli.config.custody.errors.{diagnostic_prefix}_stdin_invalid_json",
            missing_fields_key=f"cli.config.custody.errors.{diagnostic_prefix}_stdin_missing_fields",
        )
    finally:
        raw[:] = b"\x00" * len(raw)


def _read_descriptor_to_bound(descriptor: int, *, maximum_bytes: int) -> bytearray:
    """Drain ``descriptor`` up to ``maximum_bytes`` + 1, then close it.

    Reads through :func:`os.read` rather than wrapping the descriptor in a
    buffered file object: a wrapper that is garbage-collected without an
    explicit close emits a ``ResourceWarning`` and, on some hosts, closes the
    descriptor a second time. The close happens here, unconditionally, so a
    refusal on a malformed payload still leaves no descriptor open onto the
    secret.

    A short read is not end of stream on a pipe, so the loop continues until
    :func:`os.read` returns empty or the bound is exceeded.
    """
    chunks: list[bytes] = []
    total = 0
    try:
        while total <= maximum_bytes:
            chunk = os.read(descriptor, maximum_bytes + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    finally:
        # An already-closed descriptor is not a failure to report: the read
        # result stands and there is nothing left to release.
        with suppress(OSError):
            os.close(descriptor)
    combined = bytearray().join(chunks)
    chunks.clear()
    return combined


def _read_secrets_fd[SecretsModelT: BaseModel](
    model: type[SecretsModelT], *, descriptor: int, diagnostic_prefix: str = "secrets"
) -> SecretsModelT:
    """Read one bounded strict-JSON secrets object from ``descriptor``, exactly once.

    The one-shot contract is the reason this exists as its own channel rather
    than a stdin variant: the descriptor is closed as soon as it has been read,
    on the success path and on every refusal path alike, so the secret is not
    left behind a descriptor the process still holds open.

    The close IS the enforcement, and deliberately no process-local register of
    consumed descriptor numbers stands beside it. Such a register looks like a
    stronger guarantee and is in fact a false one: the operating system reissues
    a freed descriptor number immediately, so the number a caller staged a
    SECOND, genuinely different secret behind is very often the number the first
    read just released. A number-keyed guard refuses that legitimate second
    channel and blames the caller for a collision the platform created — which
    is exactly what a verb collecting two secrets, a bundle passphrase and a new
    profile passphrase, would hit on its first run. The case the register was
    meant to catch is already covered more precisely: reading a closed
    descriptor fails at the operating system and surfaces as
    ``secrets_fd_unreadable``, never as an empty payload.

    ``descriptor`` itself is a small integer on ``argv``; the secret is not.
    Standard output and standard error are refused (:data:`_RESERVED_OUTPUT_DESCRIPTORS`)
    because reading an output stream is a caller bug that would block rather
    than fail on a console-attached host. A descriptor that is not open, not
    readable, or not inherited refuses with its own message rather than the
    payload-shaped ones, so an inheritance mistake is not reported as a JSON
    fault.
    """
    if descriptor < 0 or descriptor in _RESERVED_OUTPUT_DESCRIPTORS:
        raise CliRefusedBoundaryError(
            translated_message=f"cli.config.custody.errors.{diagnostic_prefix}_fd_reserved_stream",
            context={"descriptor": str(descriptor)},
        )
    try:
        raw = _read_descriptor_to_bound(descriptor, maximum_bytes=MAX_SECRETS_BYTES)
    except OSError as exc:
        raise CliRefusedBoundaryError(
            translated_message=f"cli.config.custody.errors.{diagnostic_prefix}_fd_unreadable",
            context={"descriptor": str(descriptor)},
        ) from exc
    try:
        if len(raw) > MAX_SECRETS_BYTES:
            raise CliRefusedBoundaryError(
                translated_message=f"cli.config.custody.errors.{diagnostic_prefix}_fd_too_large",
            )
        return validate_secrets_payload(
            raw,
            model,
            invalid_json_key=f"cli.config.custody.errors.{diagnostic_prefix}_fd_invalid_json",
            missing_fields_key=f"cli.config.custody.errors.{diagnostic_prefix}_fd_missing_fields",
        )
    finally:
        raw[:] = b"\x00" * len(raw)


def select_machine_secret_channel(
    *,
    secrets_stdin: bool,
    secrets_fd: int | None,
) -> MachineSecretSelection | None:
    """Validate and return the explicit channel choice without reading it.

    Two channels supplying one passphrase is not a precedence question with a
    safe answer: whichever loses is a secret the caller staged and this process
    never consumed, left resident in a pipe the caller believes was drained.
    Selection therefore refuses the conflict before either source can be read.
    Absence remains explicit so each command can decide whether its next valid
    route is a verified terminal prompt or a refusal.
    """
    if secrets_stdin and secrets_fd is not None:
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.secrets_channel_conflict",
        )
    if secrets_stdin:
        return MachineSecretSelection(channel=MachineSecretChannel.STDIN)
    if secrets_fd is not None:
        return MachineSecretSelection(
            channel=MachineSecretChannel.FILE_DESCRIPTOR,
            descriptor=secrets_fd,
        )
    return None


def select_profile_secret_channel(
    *, profile_secrets_stdin: bool, profile_secrets_fd: int | None
) -> ProfileSecretSelection | None:
    """Validate the root-scope choice without reading or authenticating."""
    if profile_secrets_stdin and profile_secrets_fd is not None:
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.profile_secrets_channel_conflict",
        )
    if profile_secrets_stdin:
        return ProfileSecretSelection(channel=ProfileSecretChannel.STDIN)
    if profile_secrets_fd is not None:
        return ProfileSecretSelection(
            channel=ProfileSecretChannel.FILE_DESCRIPTOR,
            descriptor=profile_secrets_fd,
        )
    return None


class InputSourceIdentity(StrEnum):
    """Result of checking two stream sources without reading them."""

    SAME = "same"
    DISTINCT = "distinct"
    UNVERIFIED = "unverified"


def compare_input_sources(first: int | None, second: int | None) -> InputSourceIdentity:
    """Compare backing sources without consuming bytes or moving their cursors.

    A missing descriptor denotes the binary stream used for standard input.
    """
    if first == second:
        return InputSourceIdentity.SAME
    try:
        first_fd = sys.stdin.buffer.fileno() if first is None else first
        second_fd = sys.stdin.buffer.fileno() if second is None else second
        if first_fd == second_fd:
            return InputSourceIdentity.SAME
        if sys.platform == "win32":
            return _compare_windows_input_sources(first_fd, second_fd)
        first_stat, second_stat = os.fstat(first_fd), os.fstat(second_fd)
        comparable_types = {stat.S_IFREG, stat.S_IFIFO, stat.S_IFSOCK}
        if any(
            not info.st_ino or stat.S_IFMT(info.st_mode) not in comparable_types for info in (first_stat, second_stat)
        ):
            return InputSourceIdentity.UNVERIFIED
        return InputSourceIdentity.SAME if os.path.samestat(first_stat, second_stat) else InputSourceIdentity.DISTINCT
    except (AttributeError, ImportError, OSError, OverflowError, TypeError, ValueError):
        return InputSourceIdentity.UNVERIFIED


if sys.platform == "win32":

    def _compare_windows_input_sources(first_fd: int, second_fd: int) -> InputSourceIdentity:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        import pywintypes
        import win32file
        import winerror

        first, second = msvcrt.get_osfhandle(first_fd), msvcrt.get_osfhandle(second_fd)
        try:
            first_type, second_type = win32file.GetFileType(first), win32file.GetFileType(second)
        except pywintypes.error:
            return InputSourceIdentity.UNVERIFIED
        supported_types = {win32file.FILE_TYPE_DISK, win32file.FILE_TYPE_PIPE}
        if first_type not in supported_types or second_type not in supported_types:
            return InputSourceIdentity.UNVERIFIED
        if first_type != second_type:
            return InputSourceIdentity.DISTINCT
        if first_type == win32file.FILE_TYPE_DISK:
            return _compare_windows_file_ids(first, second)

        library = ctypes.WinDLL("api-ms-win-core-handle-l1-1-0", use_last_error=True)
        compare = library.CompareObjectHandles
        compare.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        compare.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        if compare(first, second):
            return InputSourceIdentity.SAME
        if ctypes.get_last_error() == winerror.ERROR_NOT_SAME_OBJECT:
            return InputSourceIdentity.DISTINCT
        return InputSourceIdentity.UNVERIFIED

    def _compare_windows_file_ids(first: int, second: int) -> InputSourceIdentity:
        """Compare file identity even when each descriptor opened the file independently."""
        import ctypes
        from ctypes import wintypes

        class FileIdInfo(ctypes.Structure):
            _fields_ = [("volume_serial_number", ctypes.c_uint64), ("file_id", ctypes.c_ubyte * 16)]

        file_id_info_class = 18  # FILE_INFO_BY_HANDLE_CLASS.FileIdInfo
        query = ctypes.WinDLL("kernel32").GetFileInformationByHandleEx
        query.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        query.restype = wintypes.BOOL

        identities: list[tuple[int, bytes]] = []
        for handle in (first, second):
            info = FileIdInfo()
            if not query(handle, file_id_info_class, ctypes.byref(info), ctypes.sizeof(info)) or not any(info.file_id):
                return InputSourceIdentity.UNVERIFIED
            identities.append((info.volume_serial_number, bytes(info.file_id)))
        return InputSourceIdentity.SAME if identities[0] == identities[1] else InputSourceIdentity.DISTINCT


def require_machine_secret_payload_type(model: type[object], *, refusal: str) -> None:
    """Refuse a payload model outside the strict frozen machine-secret base.

    The reader signatures already narrow ``model`` statically; this guard takes
    the wide type it defends so the refusal is reachable, and testable, for a
    model that bypassed the type checker.
    """
    if not issubclass(model, MachineSecretPayload):
        raise TypeError(refusal)


def read_machine_secret_payload[SecretsModelT: MachineSecretPayload](
    model: type[SecretsModelT],
    *,
    selection: MachineSecretSelection,
) -> SecretsModelT:
    """Read and validate one previously selected bounded machine channel."""
    require_machine_secret_payload_type(
        model, refusal="canonical machine-secret payloads must inherit MachineSecretPayload"
    )
    staged = dict(_STAGED_MACHINE_SECRET_PAYLOADS.get() or {})
    prevalidated = staged.pop(model, None)
    if prevalidated is not None:
        _STAGED_MACHINE_SECRET_PAYLOADS.set(staged or None)
        return cast(SecretsModelT, prevalidated)
    if selection.channel is MachineSecretChannel.STDIN:
        return _read_secrets_stdin(model)
    descriptor = selection.descriptor
    if descriptor is None:  # Defensive against construction outside the typed boundary.
        raise ValueError("fd machine-secret selection requires a descriptor")
    return _read_secrets_fd(model, descriptor=descriptor)


def read_profile_secret_payload[SecretsModelT: MachineSecretPayload](
    model: type[SecretsModelT], *, selection: ProfileSecretSelection
) -> SecretsModelT:
    """Read a root profile payload with canonical mechanics and distinct diagnostics."""
    require_machine_secret_payload_type(model, refusal="profile-secret payloads must inherit MachineSecretPayload")
    if selection.channel is ProfileSecretChannel.STDIN:
        return _read_secrets_stdin(model, diagnostic_prefix="profile_secrets")
    descriptor = selection.descriptor
    if descriptor is None:
        raise ValueError("fd profile-secret selection requires a descriptor")
    return _read_secrets_fd(model, descriptor=descriptor, diagnostic_prefix="profile_secrets")


def stdin_is_a_real_console() -> bool:
    """Return whether stdin is a genuine console, not merely a character device.

    ``isatty()`` is necessary but NOT sufficient on Windows. Both the ``NUL``
    device and a console-less host (a ``DETACHED_PROCESS`` spawn) report
    ``isatty() == True`` and ``GetFileType() == FILE_TYPE_CHAR`` while no
    console input queue exists behind them — so ``msvcrt.getwch()``, which
    :func:`getpass.getpass` calls on win32, BLOCKS FOREVER rather than
    returning or raising. A prompt that hangs is worse than one that refuses,
    and the operator has no way to tell the two apart.

    ``GetConsoleMode`` succeeds only for a real console handle and fails with
    ``ERROR_INVALID_HANDLE`` for both non-console cases, which discriminates
    them exactly. This is verified by probe rather than assumed: on this
    platform a real console returns mode ``0x1f7``, while ``NUL`` and a
    detached host both fail.

    Fails CLOSED. When the check cannot be completed the answer is "not a
    console", because the whole point is to never reach a promptable-looking
    channel that cannot actually be typed into. On non-win32, ``isatty()`` is
    trusted: ``getpass.unix_getpass`` opens the terminal device itself and
    surfaces a real failure instead of blocking.
    """
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        mode = wintypes.DWORD()
        return bool(kernel32.GetConsoleMode(wintypes.HANDLE(handle), ctypes.byref(mode)))
    except (OSError, ValueError, AttributeError, ImportError):
        return False


def terminal_can_prompt_for_secrets() -> bool:
    """Whether a hardened no-echo secret prompt can actually be shown here.

    The precondition :func:`prompt_secret_no_echo` enforces, exposed so a
    caller can decide WHETHER to route through that prompt without having
    to re-derive when it would refuse. A second derivation would drift
    from the refusal it is supposed to predict, which is the whole reason
    this is one predicate rather than a repeated pair of checks.

    A caller that simply wants to prompt should call
    :func:`prompt_secret_no_echo` directly and let it refuse; this exists
    for the caller choosing between the hardened prompt and a different
    channel entirely.
    """
    return stdin_is_tty() and stdin_is_a_real_console()


def _read_protected_stdin(*, maximum_bytes: int, refusal_message: str) -> bytearray:
    """Read redirected input to EOF or one byte beyond its bound."""
    if terminal_can_prompt_for_secrets():
        raise CliRefusedBoundaryError(translated_message=refusal_message)
    data = bytearray(maximum_bytes + 1)
    try:
        stream = cast("BufferedIOBase", sys.stdin.buffer)
        size = 0
        with memoryview(data) as buffer:
            while size < len(buffer):
                count = stream.readinto(buffer[size:])
                if count is None:
                    raise CliRefusedBoundaryError(translated_message=refusal_message)
                if count == 0:
                    break
                size += count
        if not 0 < size <= maximum_bytes:
            raise CliRefusedBoundaryError(translated_message=refusal_message)
        del data[size:]
        return data
    except (AttributeError, OSError, ValueError):
        data[:] = bytes(len(data))
        raise CliRefusedBoundaryError(translated_message=refusal_message) from None
    except BaseException:
        data[:] = bytes(len(data))
        raise


def read_protected_document_stdin(*, refusal_message: str) -> bytearray:
    """Borrow one binary document after authenticated readiness."""
    return _read_protected_stdin(maximum_bytes=PROTECTED_DOCUMENT_MAX_BYTES, refusal_message=refusal_message)


def read_protected_json_stdin[PayloadT: BaseModel](model: type[PayloadT], *, refusal_message: str) -> PayloadT:
    """Read one bounded, duplicate-free typed JSON frame from redirected stdin."""
    raw = _read_protected_stdin(maximum_bytes=MACHINE_SECRET_MAX_BYTES, refusal_message=refusal_message)
    try:
        return validate_secrets_payload(
            raw, model, invalid_json_key=refusal_message, missing_fields_key=refusal_message
        )
    except (CliRefusedBoundaryError, RecursionError):
        raise CliRefusedBoundaryError(translated_message=refusal_message) from None
    finally:
        raw[:] = bytes(len(raw))


def write_to_controlling_terminal(text: str) -> None:
    """Display ``text`` on the controlling terminal, bypassing ``stdout``.

    The counterpart to :func:`prompt_secret_no_echo`: that reads a secret the
    operator holds, this shows one the application minted. A recovery code
    is the case it exists for, and it is the reason this cannot go through the
    ordinary render path. Everything the CLI prints normally is capturable --
    ``> file`` redirects it, ``--format json`` folds it into an envelope a
    caller will persist, a supervisor tees it into a log. A recovery code is
    a BEARER credential over the taxpayer's whole encrypted store, so writing
    it anywhere durable is the exact defect the channel exists to prevent.

    Opening the terminal DEVICE directly (``CONOUT$`` on Windows, ``/dev/tty``
    elsewhere) resolves to the operator's screen no matter what the standard
    streams were rebound to, so the words reach a human and nothing else.

    This refuses rather than degrading. If there is no controlling terminal --
    a pipe, a CI job, a supervised child -- there is nowhere safe to show the
    secret, and falling back to ``stdout`` would write the bearer credential
    into precisely the captured stream this bypasses. A caller that cannot
    display a code must refuse the operation that mints one, not proceed
    with the operator none the wiser.

    The precondition is :func:`terminal_can_prompt_for_secrets`, NOT whether
    the device happens to open. Opening is not evidence a human is watching:
    Windows hands a detached process a freshly allocated console, so ``CONOUT$``
    opens and the write "succeeds" onto a surface nobody can see. That failure
    is worse than a refusal rather than milder -- the operator is told their
    profile is enrolled for recovery while the only copy of the code went to a
    phantom console -- so this reuses the same predicate that decides whether a
    secret may be PROMPTED for, instead of growing a second notion of what
    counts as an attached terminal.

    Raises:
        CliRefusedBoundaryError: When no interactive terminal is attached, or
            the device cannot be opened.
    """
    if not terminal_can_prompt_for_secrets():
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.no_controlling_terminal_for_secret",
        )
    device = "CONOUT$" if sys.platform == "win32" else "/dev/tty"
    try:
        # newline="" keeps the device's own line discipline: the console is a
        # DEVICE, not a tracked artefact, and forcing LF degrades Windows
        # console rendering.
        with open(device, "w", encoding=UTF_8_ENCODING, newline="") as terminal:
            terminal.write(text)
            terminal.write("\n")
            terminal.flush()
    except OSError as exc:
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.no_controlling_terminal_for_secret",
        ) from exc


def prompt_confirmation_on_controlling_terminal(prompt: str) -> bool:
    """Ask one yes/no question on the controlling terminal; anything but yes is no.

    The sibling of :func:`write_to_controlling_terminal` for a question whose
    answer is not secret but whose PLACEMENT still matters: it must not land in
    the captured standard streams that carry the command's envelope. The
    default is no, so a stray return, an empty line or end-of-file leaves the
    operator exactly where they were.
    """
    if not terminal_can_prompt_for_secrets():
        return False
    write_to_controlling_terminal(prompt)
    device = "CONIN$" if sys.platform == "win32" else "/dev/tty"
    try:
        with open(device, encoding=UTF_8_ENCODING, errors="replace") as terminal:
            answer = terminal.readline()
    except OSError:
        return False
    return answer.strip().lower() in {"y", "yes", "s", "si", "sí", "i", "igen"}


def prompt_secret_no_echo(prompt: str) -> str:
    """Read one secret from the controlling terminal with echo suppressed.

    ``prompt`` is the already-localised prompt text (callers pass ``tr(...)`` so
    the catalogue key stays statically discoverable). The typed value is never
    echoed: when echo suppression cannot be guaranteed this refuses
    (``REFUSED``, exit 2) rather than degrading to a visible read, and when the
    channel is not a real console it refuses rather than reaching a prompt that
    would block forever (see :func:`stdin_is_a_real_console`).

    :func:`getpass.getpass` silently falls back to an *echoing* read
    (``fallback_getpass``) whenever it cannot control the terminal — on Windows
    when ``sys.stdin`` has been rebound away from ``sys.__stdin__`` or ``msvcrt``
    is unavailable, and on POSIX when the descriptor cannot be resolved or
    ``termios`` refuses. Two guards close that: the ``sys.__stdin__`` identity
    precondition (checked where the stdlib itself branches on it), and promoting
    :class:`getpass.GetPassWarning` to an exception, which ``fallback_getpass``
    emits as its *first* statement — so the refusal fires before any character is
    read or displayed, covering every fallback route including ones this module
    cannot predict.

    :class:`warnings.catch_warnings` is not thread-safe, which is sound here: this
    is a blocking interactive read on a single-threaded CLI process.
    """
    if not terminal_can_prompt_for_secrets():
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.non_interactive_secret_required",
        )
    if sys.platform == "win32" and sys.stdin is not sys.__stdin__:
        # win_getpass dispatches to the echoing fallback on exactly this
        # condition; isatty() does not detect it. POSIX is excluded because
        # unix_getpass opens /dev/tty itself and suppresses echo regardless.
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.echo_suppression_unavailable",
        )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(prompt)
    except getpass.GetPassWarning as exc:
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.echo_suppression_unavailable",
        ) from exc
    except EOFError as exc:
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.non_interactive_secret_required",
        ) from exc
    except OSError as exc:
        # A console-less terminal layer can fail the underlying msvcrt/tty call;
        # surface this module's own refusal instead of the generic boundary.
        raise CliRefusedBoundaryError(
            translated_message="cli.config.custody.errors.echo_suppression_unavailable",
        ) from exc


__all__ = [
    "MACHINE_SECRET_MAX_BYTES",
    "InputSourceIdentity",
    "MachineSecretChannel",
    "MachineSecretPayload",
    "MachineSecretSelection",
    "ProfileSecretChannel",
    "ProfileSecretSelection",
    "clear_staged_machine_secret_payloads",
    "compare_input_sources",
    "prompt_confirmation_on_controlling_terminal",
    "prompt_secret_no_echo",
    "read_machine_secret_payload",
    "read_profile_secret_payload",
    "read_protected_document_stdin",
    "read_protected_json_stdin",
    "require_machine_secret_payload_type",
    "select_machine_secret_channel",
    "select_profile_secret_channel",
    "stage_machine_secret_payload",
    "terminal_can_prompt_for_secrets",
    "write_to_controlling_terminal",
]
