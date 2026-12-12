"""Hand a command its secrets through in-process descriptors.

The profile passphrase and the command's own payload each travel on their own pipe, so
the authentication gate can verify the two sources are distinct objects; the runner's
in-memory standard input has no descriptor to compare. The command reads and closes each
read end; the write end is closed here once the payload is in the pipe.
"""

from __future__ import annotations

import json
import os


def _pipe_holding(payload: dict[str, str]) -> int:
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, json.dumps(payload).encode("utf-8"))
    finally:
        os.close(write_end)
    return read_end


def machine_secret_descriptor_option(payload: dict[str, str]) -> tuple[str, str]:
    """Return ``("--secrets-fd", "<n>")`` for a pipe already holding ``payload`` as one JSON object."""
    return "--secrets-fd", str(_pipe_holding(payload))


def profile_secret_descriptor_option(passphrase: str) -> tuple[str, str]:
    """Return ``("--profile-secrets-fd", "<n>")`` for a pipe already holding the profile passphrase."""
    return "--profile-secrets-fd", str(_pipe_holding({"profile_passphrase": passphrase}))


__all__ = ["machine_secret_descriptor_option", "profile_secret_descriptor_option"]
