"""Installed MCP entry point: the stdio server, or the door serving over HTTP with its bind and port."""

from __future__ import annotations

import argparse
import asyncio
import io
import ipaddress
import json
import os
import sys
from dataclasses import asdict
from importlib.metadata import version
from typing import TYPE_CHECKING, BinaryIO, TextIO, cast
from uuid import UUID

from cadrumo.core.pydantic_plugins import disable_pydantic_plugins

if TYPE_CHECKING:
    from .http_door import DoorBind, DoorBindResult

_ALL_INTERFACES = "all"
_THIS_COMPUTER = "this-computer"
_BIND_FAILED_EXIT = 4


def _argument_parser() -> argparse.ArgumentParser:
    """Declare the profile, protected-reference and surface arguments of the MCP server."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile-id",
        type=UUID,
        help="the profile of the enrolled key; given alone, its sign-in is resumed only while it is selected",
    )
    parser.add_argument(
        "--credential-reference",
        type=lambda value: UUID(value) if value else None,
        help="the protected reference of a key the person issued with config automation; requires --profile-id",
    )
    parser.add_argument("--surface", help="the named surface to serve; every tool and operation when omitted")
    door = parser.add_argument_group("HTTP door", "serve over HTTP instead of stdio; every request needs a key")
    door.add_argument("--http", action="store_true", help="serve the door over HTTP rather than stdio")
    door.add_argument("--port", type=int, help="the port the door listens on, from 1024 to 65535; required with --http")
    door.add_argument(
        "--bind",
        default=_ALL_INTERFACES,
        help=(
            f"where beyond loopback the door is reached: {_ALL_INTERFACES!r} (every IPv4 and IPv6 interface, "
            f"the default), {_THIS_COMPUTER!r} (loopback only), or one IPv4 or IPv6 address of this computer"
        ),
    )
    return parser


def _door_bind(parser: argparse.ArgumentParser, args: argparse.Namespace) -> DoorBind:
    """Return the bind ``args`` choose, refusing the stdio options and a missing or invalid port or address."""
    from .http_door import DoorBind, DoorReach

    if args.profile_id is not None or args.credential_reference is not None or args.surface is not None:
        parser.error(
            "--profile-id, --credential-reference and --surface belong to stdio; --http serves each key's profile"
        )
    if args.port is None:
        parser.error("--http needs --port")
    if args.bind == _ALL_INTERFACES:
        reach, address = DoorReach.ALL_INTERFACES, None
    elif args.bind == _THIS_COMPUTER:
        reach, address = DoorReach.THIS_COMPUTER, None
    else:
        try:
            reach, address = DoorReach.ONE_ADDRESS, ipaddress.ip_address(args.bind)
        except ValueError:
            parser.error(f"--bind takes {_ALL_INTERFACES!r}, {_THIS_COMPUTER!r} or an IP address, not {args.bind!r}")
    try:
        return DoorBind(args.port, reach, address)
    except ValueError as error:
        parser.error(str(error))


def _report_bind(result: DoorBindResult) -> None:
    """Write each state the door's listener reaches as one JSON line on stdout."""
    sys.stdout.write(json.dumps(asdict(result), separators=(",", ":")) + "\n")
    sys.stdout.flush()


async def _serve_door(bind: DoorBind) -> int:
    from .http_door import DoorBindState, DoorListener, refusing_application

    listener = DoorListener(refusing_application(), on_state=_report_bind)
    opened = await listener.open(bind)
    if opened.state in (DoorBindState.PORT_IN_USE, DoorBindState.BIND_FAILED):
        return _BIND_FAILED_EXIT
    try:
        await asyncio.Event().wait()
    finally:
        await listener.close()
    return 0


def main() -> None:
    """Serve the person's sign-in on the selected profile or one profile's enrolled key, or the HTTP door."""
    disable_pydantic_plugins()
    if isinstance(sys.stderr, io.TextIOWrapper):
        # The generic form is for static analysis; TextIOWrapper is not subscriptable at runtime.
        cast("io.TextIOWrapper[BinaryIO]", sys.stderr).reconfigure(newline="\n")
    parser = _argument_parser()
    args = parser.parse_args()
    bind = _door_bind(parser, args) if args.http else None
    if bind is None and (args.port is not None or args.bind != _ALL_INTERFACES):
        parser.error("--port and --bind belong to the HTTP door; add --http")
    if args.credential_reference is not None and args.profile_id is None:
        parser.error("--credential-reference names the key of one profile; give that profile with --profile-id")
    required_version = os.environ.get("CADRUMO_MCP_REQUIRED_VERSION")
    if required_version is not None and version("cadrumo") != required_version:
        parser.error("installed Cadrumo cohort does not match the required version")
    if bind is not None:
        from cadrumo.core.logging import configure_logging, register_first_party_logger

        register_first_party_logger("cadrumo_mcp")
        configure_logging()
        try:
            raise SystemExit(asyncio.run(_serve_door(bind)))
        except KeyboardInterrupt:
            raise SystemExit(0) from None
    from .surfaces import DEFAULT_MCP_SURFACE, MCP_SURFACES, mcp_surface

    try:
        surface = mcp_surface(DEFAULT_MCP_SURFACE if args.surface is None else args.surface)
    except KeyError:
        known = ", ".join(sorted(MCP_SURFACES))
        parser.error(f"unknown surface {args.surface!r}; the surfaces this version serves are: {known}")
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
        cast(TextIO, sys.stderr).write("Cadrumo MCP requires the MCP SDK installed with cadrumo.\n")
        raise SystemExit(3) from None
