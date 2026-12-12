"""Installed MCP entry point: the stdio server, or the door the desktop starts with its pipe to serve over HTTP."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import sys
from importlib.metadata import version
from typing import BinaryIO, TextIO, cast
from uuid import UUID

from cadrumo.core.i18n.render import tr
from cadrumo.core.pydantic_plugins import disable_pydantic_plugins
from cadrumo.core.terminal_encoding import encode_terminal_text


def _argument_parser() -> argparse.ArgumentParser:
    """Declare the profile, protected-reference and surface arguments of the MCP server, in the output language."""
    parser = argparse.ArgumentParser(description=tr("mcp.cli.description"))
    parser.add_argument("--profile-id", type=UUID, help=tr("mcp.cli.profile_id_help"))
    parser.add_argument(
        "--credential-reference",
        type=lambda value: UUID(value) if value else None,
        help=tr("mcp.cli.credential_reference_help"),
    )
    parser.add_argument("--surface", help=tr("mcp.cli.surface_help"))
    door = parser.add_argument_group(tr("mcp.cli.door_title"), tr("mcp.cli.door_help"))
    door.add_argument("--http", action="store_true", help=tr("mcp.cli.http_help"))
    door.add_argument("--starter-pipe", action="store_true", help=tr("mcp.cli.starter_pipe_help"))
    return parser


def _report(document: dict[str, object]) -> None:
    """Write each state the door reaches as one JSON line on stdout."""
    sys.stdout.write(encode_terminal_text(json.dumps(document, separators=(",", ":"))) + "\n")
    sys.stdout.flush()


def _serve_door(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Serve the door from the desktop's pipe until the pipe closes."""
    if args.profile_id is not None or args.credential_reference is not None or args.surface is not None:
        parser.error(tr("mcp.cli.error.stdio_arguments_with_http"))
    if not args.starter_pipe:
        parser.error(tr("mcp.cli.error.http_without_starter_pipe"))
    if sys.stdin is None:
        # No standard input at all is a pipe already closed: the door has no starter and exits.
        raise SystemExit(0)
    from cadrumo.core.logging import configure_logging, register_first_party_logger
    from cadrumo.core.paths import effective_storage_root

    from .http_door import DoorProcess

    register_first_party_logger("cadrumo_mcp")
    configure_logging()
    door = DoorProcess(effective_storage_root().resolve(), report=_report)
    try:
        asyncio.run(door.run(cast(io.BufferedIOBase, sys.stdin.buffer)))
    except KeyboardInterrupt:
        raise SystemExit(0) from None
    raise SystemExit(0)


def main() -> None:
    """Serve the person's sign-in on the selected profile or one profile's enrolled key, or the HTTP door."""
    disable_pydantic_plugins()
    if isinstance(sys.stderr, io.TextIOWrapper):
        # The generic form is for static analysis; TextIOWrapper is not subscriptable at runtime.
        cast("io.TextIOWrapper[BinaryIO]", sys.stderr).reconfigure(newline="\n")
    parser = _argument_parser()
    args = parser.parse_args()
    if args.starter_pipe and not args.http:
        parser.error(tr("mcp.cli.error.starter_pipe_without_http"))
    if args.credential_reference is not None and args.profile_id is None:
        parser.error(tr("mcp.cli.error.credential_reference_without_profile"))
    required_version = os.environ.get("CADRUMO_MCP_REQUIRED_VERSION")
    if required_version is not None and version("cadrumo") != required_version:
        parser.error(tr("mcp.cli.error.cohort_mismatch"))
    if args.http:
        _serve_door(parser, args)
    from .surfaces import DEFAULT_MCP_SURFACE, MCP_SURFACES, mcp_surface

    try:
        surface = mcp_surface(DEFAULT_MCP_SURFACE if args.surface is None else args.surface)
    except KeyError:
        known = ", ".join(sorted(MCP_SURFACES))
        parser.error(tr("mcp.cli.error.unknown_surface", surface=repr(args.surface), known=known))
    from cadrumo.core.logging import configure_logging, register_first_party_logger

    register_first_party_logger("cadrumo_mcp")
    configure_logging()
    from cadrumo.core.diagnostic_log import diagnostic_process

    try:
        from .server import serve

        with diagnostic_process("external_client"):
            serve(profile_id=args.profile_id, credential_reference=args.credential_reference, surface=surface)
    except ModuleNotFoundError as error:
        if error.name != "mcp":
            raise
        # stderr's platform-dependent stdlib annotation includes Any; the text stream contract is stable.
        cast(TextIO, sys.stderr).write(tr("mcp.cli.error.sdk_missing") + "\n")
        raise SystemExit(3) from None


if __name__ == "__main__":
    main()
