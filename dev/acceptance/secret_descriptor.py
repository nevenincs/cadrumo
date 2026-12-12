"""Run one child with a secret on its own inherited descriptor and a payload on stdin.

A command that reads a document on standard input cannot also take the profile
passphrase there: the CLI refuses two inputs on one stream. The passphrase then
travels on ``--profile-secrets-fd`` through an anonymous pipe the child
inherits, and the document keeps stdin.

On POSIX the pipe's read end keeps its number in the child through
``pass_fds``. On Windows :mod:`subprocess` hands a child no C runtime
descriptor beyond the standard three, so the child is started directly with
``CreateProcessW``: the pipe's HANDLE is on an explicit inheritance allowlist,
and the C runtime's inherited-descriptor table in ``STARTUPINFO.lpReserved2``
names it as descriptor :data:`WINDOWS_CHILD_DESCRIPTOR`. The child's C runtime
maps that HANDLE to the descriptor at start-up, the same table
:func:`os.spawnv` writes, and the console-script launcher forwards it to the
interpreter it starts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path

from cadrumo.core.type_guards import is_str_keyed_dict

#: The descriptor number a Windows child sees the secret pipe on: the first after stdin, stdout and stderr.
WINDOWS_CHILD_DESCRIPTOR = 3

#: Far past the descriptors any launcher in the chain holds open, so the child was never given it.
UNGIVEN_DESCRIPTOR_OFFSET = 40

#: The refusal's machine code when the CLI rejects what it read at its boundary.
_BOUNDARY_REFUSAL = "REFUSED_CLI_BOUNDARY"


def run_with_secret_descriptor(
    build_argv: Callable[[int], Sequence[str]],
    *,
    secret: bytes,
    input_text: str,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Run ``build_argv(descriptor)`` with ``secret`` readable on ``descriptor`` and ``input_text`` on stdin.

    The parent's read end is closed as soon as the child exists, and the
    secret is then written from its own thread, whose write end it closes, so
    the child reads it to end of stream. Stdin is fed the same way. Written
    before the launch, a secret larger than the pipe buffer would block with
    no reader yet; fed while the child runs, neither input lets a child that
    never reads it hold the run past ``timeout``. Output is decoded as UTF-8 with universal newlines, as
    :func:`subprocess.run` does in text mode, and a child still running at
    ``timeout`` is terminated and reported with
    :class:`subprocess.TimeoutExpired`.
    """
    feed = _SecretFeed(secret)
    try:
        if sys.platform == "win32":
            return _run_windows(
                build_argv(WINDOWS_CHILD_DESCRIPTOR),
                secret_handle=feed.read_end,
                after_spawn=feed.start,
                input_text=input_text,
                cwd=cwd,
                env=env,
                timeout=timeout,
            )
        # The test tree is not installed, and installed children import this module through
        # the acceptance CLI helpers; keep that parent-only dependency out of their import graph.
        from cadrumo.tests.audited_process import run_audited_process

        completed = run_audited_process(
            build_argv(feed.read_end),
            capture_output=True,
            cwd=cwd,
            env=env,
            input=input_text.encode("utf-8"),
            timeout=timeout,
            pass_fds=(feed.read_end,),
            after_spawn=lambda _process: feed.start(),
        )
        return subprocess.CompletedProcess(
            completed.args,
            completed.returncode,
            _decode(_captured(completed.stdout)),
            _decode(_captured(completed.stderr)),
        )
    finally:
        feed.finish()


def launcher_secret_refusal(
    launcher: Path,
    *,
    descriptor_offset: int,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> dict[str, object]:
    """Run ``launcher config profile create --secrets-fd`` with a ``{}`` secret and return its refusal's context.

    The command reads its descriptor before anything else needs a runtime, so
    the refusal says whether the CLI behind the launcher read the secret or
    could not reach the descriptor at all. The secret is a well-formed object
    without the passphrase fields, so the command refuses either way and
    creates no profile. ``descriptor_offset`` is added to the descriptor the
    child is given; :data:`UNGIVEN_DESCRIPTOR_OFFSET` names one it never holds,
    which is what a launcher that dropped the descriptor would leave the CLI.
    """
    completed = run_with_secret_descriptor(
        lambda descriptor: [
            str(launcher),
            "--format",
            "json",
            "config",
            "profile",
            "create",
            "Synthetic launcher subject",
            "--secrets-fd",
            str(descriptor + descriptor_offset),
        ],
        secret=b"{}",
        input_text="",
        cwd=cwd,
        env=env,
        timeout=timeout,
    )
    if completed.returncode != 2:
        raise AssertionError(f"the launcher did not refuse at the CLI boundary: {completed}")
    error = json.loads(completed.stderr)["error"]
    context: object = error["context"]
    if error["code"] != _BOUNDARY_REFUSAL or not is_str_keyed_dict(context):
        raise AssertionError(f"the launcher refused with another error: {error}")
    return context


class _SecretFeed:
    """The secret's pipe: the child inherits its read end, and a thread writes it once the child exists."""

    def __init__(self, secret: bytes) -> None:
        self.read_end, self._write_end = os.pipe()
        self._secret = secret
        self._read_open = True
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Close the parent's read end, which the child now holds, and write the secret from its own thread.

        With the parent's copy closed, a child that exits or is stopped without
        reading breaks the pipe, which ends the writer.
        """
        self._close_read_end()
        self._thread = threading.Thread(target=_feed, args=(self._write_end, self._secret), daemon=True)
        self._thread.start()

    def finish(self) -> None:
        """Release both ends: the writer closes its own once started, otherwise it is closed unwritten here."""
        self._close_read_end()
        if self._thread is None:
            os.close(self._write_end)
        else:
            self._thread.join()

    def _close_read_end(self) -> None:
        if self._read_open:
            self._read_open = False
            os.close(self.read_end)


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


def _captured(output: str | bytes | None) -> bytes:
    if not isinstance(output, bytes):
        raise TypeError("the child's output was not captured as bytes")
    return output


def _decode(data: bytes) -> str:
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _drain(descriptor: int, sink: list[bytes]) -> None:
    while chunk := os.read(descriptor, 65536):
        sink.append(chunk)


def _feed(descriptor: int, data: bytes) -> None:
    """Write ``data`` and close ``descriptor``, which this call owns."""
    try:
        # A child that exits or is stopped without reading its input breaks the pipe; its exit status tells why.
        with suppress(OSError):
            _write_all(descriptor, data)
    finally:
        os.close(descriptor)


if sys.platform == "win32":
    import ctypes
    import msvcrt
    import struct
    from ctypes import wintypes

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _CREATE_UNICODE_ENVIRONMENT = 0x00000400
    _EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    _STARTF_USESTDHANDLES = 0x00000100
    _PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
    _WAIT_TIMEOUT = 0x00000102
    _INFINITE = 0xFFFFFFFF
    #: The C runtime's per-descriptor flags for an open pipe (``FOPEN | FPIPE``).
    _CRT_OPEN_PIPE = 0x01 | 0x08

    class _StartupInfo(ctypes.Structure):
        _fields_ = (
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        )

    class _StartupInfoEx(ctypes.Structure):
        _fields_ = (("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p))

    class _ProcessInformation(ctypes.Structure):
        _fields_ = (
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        )

    _KERNEL32.InitializeProcThreadAttributeList.argtypes = (
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    )
    _KERNEL32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    _KERNEL32.UpdateProcThreadAttribute.argtypes = (
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    _KERNEL32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    _KERNEL32.DeleteProcThreadAttributeList.argtypes = (ctypes.c_void_p,)
    _KERNEL32.DeleteProcThreadAttributeList.restype = None
    _KERNEL32.CreateProcessW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_StartupInfoEx),
        ctypes.POINTER(_ProcessInformation),
    )
    _KERNEL32.CreateProcessW.restype = wintypes.BOOL
    _KERNEL32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _KERNEL32.WaitForSingleObject.restype = wintypes.DWORD
    _KERNEL32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _KERNEL32.TerminateProcess.restype = wintypes.BOOL
    _KERNEL32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _KERNEL32.GetExitCodeProcess.restype = wintypes.BOOL
    _KERNEL32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _KERNEL32.CloseHandle.restype = wintypes.BOOL

    def _check(succeeded: object) -> None:
        if not succeeded:
            raise ctypes.WinError(ctypes.get_last_error())

    def _inherited_descriptor_table(handles: Sequence[int]) -> bytes:
        """Encode the C runtime's ``lpReserved2`` table: a count, one flag byte per descriptor, then the HANDLEs."""
        handle_format = "Q" if ctypes.sizeof(ctypes.c_void_p) == 8 else "I"
        return (
            struct.pack("<i", len(handles))
            + bytes([_CRT_OPEN_PIPE]) * len(handles)
            + struct.pack(f"<{len(handles)}{handle_format}", *handles)
        )

    def _run_windows(
        argv: Sequence[str],
        *,
        secret_handle: int,
        after_spawn: Callable[[], None],
        input_text: str,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        """Start ``argv`` with an allowlisted HANDLE named as a C runtime descriptor, then collect it.

        ``after_spawn`` runs once the child exists, before it is collected.
        """
        stdin_read, stdin_write = os.pipe()
        stdout_read, stdout_write = os.pipe()
        stderr_read, stderr_write = os.pipe()
        open_ends = {stdin_read, stdin_write, stdout_read, stdout_write, stderr_read, stderr_write}
        try:
            handles = [
                msvcrt.get_osfhandle(descriptor)
                for descriptor in (stdin_read, stdout_write, stderr_write, secret_handle)
            ]
            process = _create_process(argv, handles=handles, cwd=cwd, env=env)
            for descriptor in (stdin_read, stdout_write, stderr_write):
                _close(descriptor, open_ends)
            after_spawn()
            return _collect(
                argv,
                process,
                stdin_write=stdin_write,
                stdout_read=stdout_read,
                stderr_read=stderr_read,
                open_ends=open_ends,
                input_text=input_text,
                timeout=timeout,
            )
        finally:
            for descriptor in tuple(open_ends):
                _close(descriptor, open_ends)

    def _close(descriptor: int, open_ends: set[int]) -> None:
        """Close a descriptor this run still owns, exactly once."""
        if descriptor in open_ends:
            open_ends.discard(descriptor)
            os.close(descriptor)

    def _create_process(
        argv: Sequence[str], *, handles: Sequence[int], cwd: Path, env: Mapping[str, str]
    ) -> _ProcessInformation:
        size = ctypes.c_size_t(0)
        _KERNEL32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        _check(_KERNEL32.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)))
        try:
            allowlist = (wintypes.HANDLE * len(handles))(*handles)
            _check(
                _KERNEL32.UpdateProcThreadAttribute(
                    attributes,
                    0,
                    _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                    allowlist,
                    ctypes.sizeof(allowlist),
                    None,
                    None,
                )
            )
            table = _inherited_descriptor_table(handles)
            table_buffer = ctypes.create_string_buffer(table, len(table))
            startup = _StartupInfoEx()
            startup.StartupInfo.cb = ctypes.sizeof(_StartupInfoEx)
            startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput, startup.StartupInfo.hStdOutput, startup.StartupInfo.hStdError = handles[:3]
            startup.StartupInfo.cbReserved2 = len(table)
            startup.StartupInfo.lpReserved2 = ctypes.cast(table_buffer, ctypes.c_void_p)
            startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
            block = "".join(f"{key}={value}\0" for key, value in env.items()) + "\0"
            environment = ctypes.create_unicode_buffer(block, len(block))
            command_line = ctypes.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
            process = _ProcessInformation()
            # A handle list admits only inheritable handles, and while these are inheritable any other
            # inheriting spawn in this process would receive them too; so they are inheritable for this call alone.
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            try:
                created = _KERNEL32.CreateProcessW(
                    None,
                    command_line,
                    None,
                    None,
                    True,
                    _CREATE_UNICODE_ENVIRONMENT | _EXTENDED_STARTUPINFO_PRESENT,
                    environment,
                    str(cwd),
                    ctypes.byref(startup),
                    ctypes.byref(process),
                )
                failure = ctypes.get_last_error()
            finally:
                for handle in handles:
                    os.set_handle_inheritable(handle, False)
            if not created:
                raise ctypes.WinError(failure)
        finally:
            _KERNEL32.DeleteProcThreadAttributeList(attributes)
        _KERNEL32.CloseHandle(process.hThread)
        return process

    def _collect(
        argv: Sequence[str],
        process: _ProcessInformation,
        *,
        stdin_write: int,
        stdout_read: int,
        stderr_read: int,
        open_ends: set[int],
        input_text: str,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        """Feed stdin and drain both outputs while waiting, terminating the child at ``timeout``.

        Stdin is fed from its own thread, as :meth:`subprocess.Popen.communicate`
        does: written here, a document larger than the pipe buffer would block
        until the child read it, and the timeout would not start.
        """
        stdout: list[bytes] = []
        stderr: list[bytes] = []
        threads = [
            threading.Thread(target=_drain, args=(stdout_read, stdout), daemon=True),
            threading.Thread(target=_drain, args=(stderr_read, stderr), daemon=True),
            threading.Thread(target=_feed, args=(stdin_write, input_text.encode("utf-8")), daemon=True),
        ]
        try:
            for thread in threads:
                thread.start()
            open_ends.discard(stdin_write)  # the feeding thread closes it
            timed_out = _KERNEL32.WaitForSingleObject(process.hProcess, int(timeout * 1000)) == _WAIT_TIMEOUT
            if timed_out:
                _KERNEL32.TerminateProcess(process.hProcess, 1)
                _KERNEL32.WaitForSingleObject(process.hProcess, _INFINITE)
            for thread in threads:
                thread.join()
            if timed_out:
                raise subprocess.TimeoutExpired(list(argv), timeout, b"".join(stdout), b"".join(stderr))
            code = wintypes.DWORD()
            _check(_KERNEL32.GetExitCodeProcess(process.hProcess, ctypes.byref(code)))
        finally:
            _KERNEL32.CloseHandle(process.hProcess)
        return subprocess.CompletedProcess(list(argv), code.value, _decode(b"".join(stdout)), _decode(b"".join(stderr)))
