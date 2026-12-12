"""Declarative command specs for the live justificante CLI commands."""

from __future__ import annotations

from cadrumo_client.commands.parameters import ArgumentSpec, OptionSpec
from cadrumo_client.commands.secret_contracts import MachineSecretFieldSpec, MachineSecretSpec, MachineSecretVariantSpec
from cadrumo_client.commands.secret_parameters import MACHINE_SECRET_FD_OPTION, MACHINE_SECRET_STDIN_OPTION
from cadrumo_client.commands.shared_contracts import (
    PATH_VALUE,
    DeferredTarget,
    LazyBinding,
    ParameterConstraint,
    ParameterDefault,
    ResultSchemaSpec,
    SchemaState,
    ValueContract,
    translation_key,
)
from cadrumo_client.commands.spec import CommandSpec
from cadrumo_client.contracts.command_ports import CommandNodeKind

from ...core.transport_locus import TransportLocus, TransportRole, TransportShape
from .app_live_command_spec_support import (
    ENCRYPTED_LOCAL_READ_POLICY,
    LEAF_INVOCATION,
    METADATA_GROUP_INVOCATION,
    METADATA_POLICY,
    NO_RESULT_SCHEMA,
    PROFILE_BOUND_NETWORK_CAPTURE_POLICY,
    REQUIRED_MODELO_OPTION,
    REQUIRED_PERIOD_OPTION,
    REQUIRED_YEAR_OPTION,
)
from .modelo_nonwork_command_spec_policies import MODEL_WRITE
from .page_options import PAGE_OPTIONS

LIVE_JUSTIFICANTE_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_live_justificante",
        "app_live",
        "justificante",
        kind=CommandNodeKind.GROUP,
        help_key=translation_key("cli.app.live.justificante.app_help"),
        short_help_key=None,
        invocation=METADATA_GROUP_INVOCATION,
        parameters=(),
        policy=METADATA_POLICY,
        handler=None,
        result_schema=NO_RESULT_SCHEMA,
    ),
    CommandSpec(
        "app_live_justificante_import",
        "app_live_justificante",
        "import",
        kind=CommandNodeKind.LEAF,
        help_key=translation_key("cli.app.live.justificante.import_help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            REQUIRED_MODELO_OPTION,
            REQUIRED_YEAR_OPTION,
            REQUIRED_PERIOD_OPTION,
            OptionSpec(
                name="file",
                declarations=("--file",),
                value=PATH_VALUE,
                default=ParameterDefault.required(),
                help_key=translation_key("cli.app.live.justificante.import_file_help"),
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            MACHINE_SECRET_STDIN_OPTION,
            MACHINE_SECRET_FD_OPTION,
        ),
        policy=MODEL_WRITE,
        handler=LazyBinding.available(
            DeferredTarget(".app_live_justificante_commands", "justificante_import", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".app_live_justificante_results", "JustificanteImportResult", __package__),
            identity="app.live.justificante.import",
        ),
        machine_secret=MachineSecretSpec(
            (
                MachineSecretVariantSpec(
                    "receipt",
                    (MachineSecretFieldSpec("csv"),),
                    DeferredTarget(".app_live_justificante_commands", "JustificanteImportSecrets", __package__),
                ),
            ),
        ),
    ),
    CommandSpec(
        "app_live_justificante_pull",
        "app_live_justificante",
        "pull",
        kind=CommandNodeKind.LEAF,
        help_key=translation_key("cli.app.live.justificante.pull_help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            REQUIRED_MODELO_OPTION,
            REQUIRED_YEAR_OPTION,
            REQUIRED_PERIOD_OPTION,
        ),
        policy=PROFILE_BOUND_NETWORK_CAPTURE_POLICY,
        handler=LazyBinding.available(
            DeferredTarget(".app_live_justificante_commands", "justificante_pull", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".app_live_justificante_results", "JustificanteCaptureResult", __package__),
            identity="app.live.justificante.pull",
        ),
    ),
    CommandSpec(
        "app_live_justificante_list",
        "app_live_justificante",
        "list",
        kind=CommandNodeKind.LEAF,
        help_key=translation_key("cli.app.live.justificante.list_help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=PAGE_OPTIONS,
        policy=ENCRYPTED_LOCAL_READ_POLICY,
        handler=LazyBinding.available(
            DeferredTarget(".app_live_justificante_commands", "justificante_list", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".app_live_justificante_results", "JustificanteListResult", __package__),
            identity="app.live.justificante.list",
        ),
    ),
    CommandSpec(
        "app_live_justificante_view",
        "app_live_justificante",
        "view",
        kind=CommandNodeKind.LEAF,
        help_key=translation_key("cli.app.live.justificante.view_help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            ArgumentSpec(
                name="snapshot_id",
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.required(),
                help_key=translation_key("cli.app.live.justificante.snapshot_id_help"),
                constraint=ParameterConstraint(minimum=None, maximum=None),
            ),
        ),
        policy=ENCRYPTED_LOCAL_READ_POLICY,
        handler=LazyBinding.available(
            DeferredTarget(".app_live_justificante_commands", "justificante_view", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".app_live_justificante_results", "JustificanteViewResult", __package__),
            identity="app.live.justificante.view",
        ),
    ),
)

__all__ = ["LIVE_JUSTIFICANTE_COMMAND_SPECS"]
"""Authored CommandSpec declarations for the live justificante service."""
"""Authored CommandSpec declarations for the live justificante service."""
