"""Declarative command specs for the live sync status CLI command."""

from __future__ import annotations

from cadrumo_client.commands.shared_contracts import (
    DeferredTarget,
    LazyBinding,
    ResultSchemaSpec,
    SchemaState,
    translation_key,
)
from cadrumo_client.commands.spec import CommandSpec
from cadrumo_client.contracts.command_ports import CommandNodeKind

from .app_live_command_spec_support import (
    ENCRYPTED_LOCAL_READ_POLICY,
    LEAF_INVOCATION,
    METADATA_GROUP_INVOCATION,
    METADATA_POLICY,
    NO_RESULT_SCHEMA,
)

LIVE_SYNC_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_live_sync",
        "app_live",
        "sync",
        kind=CommandNodeKind.GROUP,
        help_key=translation_key("cli.app.live.sync.app_help"),
        short_help_key=None,
        invocation=METADATA_GROUP_INVOCATION,
        parameters=(),
        policy=METADATA_POLICY,
        handler=None,
        result_schema=NO_RESULT_SCHEMA,
    ),
    CommandSpec(
        "app_live_sync_status",
        "app_live_sync",
        "status",
        kind=CommandNodeKind.LEAF,
        help_key=translation_key("cli.app.live.sync.status_help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(),
        policy=ENCRYPTED_LOCAL_READ_POLICY,
        handler=LazyBinding.available(DeferredTarget(".app_live_sync_commands", "sync_status", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".app_live_sync_results", "SyncStatusResult", __package__),
            identity="app.live.sync.status",
        ),
    ),
)

__all__ = ["LIVE_SYNC_COMMAND_SPECS"]
