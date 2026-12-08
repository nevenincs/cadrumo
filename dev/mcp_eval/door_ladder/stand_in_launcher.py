"""Place the stand-in provider under a provider program's name, in a directory of its own.

On POSIX the program is the stand-in source with a shebang naming this
environment's interpreter in isolated mode. On Windows a provider program is
an executable image, so the program is a copy of this environment's
console-script launcher whose embedded script is replaced by the stand-in
source, in its script resource and as the image's last archive, which the
interpreter runs; the launcher's own interpreter path is kept. A sidecar file beside the
program names the directory its records go to.
"""

from __future__ import annotations

import ctypes
import io
import os
import shutil
import sys
import sysconfig
import zipfile
from pathlib import Path
from typing import Final

from .product_facts import door_entry_path

_RT_RCDATA: Final = 10
_SCRIPT_RESOURCE: Final = "UV_SCRIPT_DATA"
_NEUTRAL_LANGUAGE: Final = 0
SIDECAR: Final = "stand-in-records.txt"
SOURCE: Final = Path(__file__).with_name("stand_in_provider.py")


def _script_archive(source: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("__main__.py", source)
    return buffer.getvalue()


def _replace_windows_script(image: Path, archive: bytes) -> None:
    """Replace the launcher copy's script resource.

    The ``sys.platform`` block establishes the platform for the Windows API, so
    checkers analysing for another platform resolve its references.
    """
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.BeginUpdateResourceW.restype = wintypes.HANDLE
        kernel.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
        kernel.UpdateResourceW.restype = wintypes.BOOL
        kernel.UpdateResourceW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            wintypes.WORD,
            ctypes.c_char_p,
            wintypes.DWORD,
        ]
        kernel.EndUpdateResourceW.restype = wintypes.BOOL
        kernel.EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
        update = kernel.BeginUpdateResourceW(str(image), False)
        if not update:
            raise OSError(ctypes.get_last_error(), "the launcher copy refused a resource update")
        if not kernel.UpdateResourceW(
            update, ctypes.c_void_p(_RT_RCDATA), _SCRIPT_RESOURCE, _NEUTRAL_LANGUAGE, archive, len(archive)
        ):
            error = ctypes.get_last_error()
            kernel.EndUpdateResourceW(update, True)
            raise OSError(error, "the launcher copy refused the stand-in script")
        if not kernel.EndUpdateResourceW(update, False):
            raise OSError(ctypes.get_last_error(), "the launcher copy did not take the stand-in script")


def place_stand_in(directory: Path, program: str, records: Path) -> Path:
    """Write the stand-in as ``program`` in ``directory`` and return its path; records go to ``records``."""
    directory.mkdir(parents=True, exist_ok=True)
    records.mkdir(parents=True, exist_ok=True)
    source = SOURCE.read_text(encoding="utf-8")
    if sys.platform == "win32":
        target = directory / f"{program}.exe"
        shutil.copyfile(door_entry_path(), target)
        archive = _script_archive(source)
        _replace_windows_script(target, archive)
        # The interpreter runs the image as a zip application, reading the last archive in the file.
        with target.open("ab") as image:
            image.write(archive)
    else:
        interpreter = Path(sysconfig.get_path("scripts")) / "python"
        target = directory / program
        target.write_text(f"#!{interpreter.resolve()} -I\n{source}", encoding="utf-8")
        os.chmod(target, 0o700)
    (directory / SIDECAR).write_text(str(records.resolve()), encoding="utf-8")
    return target
