"""Declarative command spec for the modelo export archive command outside a work unit."""

from __future__ import annotations

from cadrumo_client.commands.parameters import ArgumentSpec, OptionSpec
from cadrumo_client.commands.shared_contracts import (
    DeferredTarget,
    LazyBinding,
    ParameterConstraint,
    ParameterDefault,
    ResultSchemaSpec,
    SchemaState,
    TranslationKey,
    ValueContract,
)
from cadrumo_client.commands.spec import CommandSpec, InvocationSpec
from cadrumo_client.contracts.command_ports import CommandNodeKind

from ...core.transport_locus import TransportLocus, TransportRole, TransportShape
from .modelo_nonwork_command_spec_policies import CALCULATION_WRITE
from .modelo_nonwork_common_command_parameters import (
    CALCULATION_REVISION_SELECTOR_OPTIONS,
    FILING_ELECTION_OPTIONS,
)

MODELO_NONWORK_EXPORT_ARCHIVE_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_modelo_export_archive_build",
        "app_modelo_export_archive",
        "build",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.modelo.export_archive.build_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(
            ArgumentSpec(
                name="work_unit_id",
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.modelo.export_archive.work_unit_id_help"),
            ),
            *CALCULATION_REVISION_SELECTOR_OPTIONS,
            OptionSpec(
                name="output",
                declarations=("--output",),
                value=ValueContract(DeferredTarget("pathlib", "Path")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.modelo.export_archive.output_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
                transport_locus=TransportLocus.LOCAL_OUT,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            OptionSpec(
                name="revision",
                declarations=("--revision",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.modelo.export_archive.revision_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
            ),
            OptionSpec(
                name="actor",
                declarations=("--by",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.modelo.export_archive.actor_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
            ),
            *FILING_ELECTION_OPTIONS,
            OptionSpec(
                name="notes",
                declarations=("--notes",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(""),
                help_key=TranslationKey("cli.app.modelo.export_archive.notes_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
            ),
        ),
        policy=CALCULATION_WRITE,
        handler=LazyBinding.available(
            DeferredTarget(".modelo_export_archive_commands", "export_archive_build", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            DeferredTarget(".modelo_export_archive_results", "ModeloExportArchiveBuildResult", __package__),
            identity="modelo.export_archive.build",
        ),
    ),
)

__all__ = ["MODELO_NONWORK_EXPORT_ARCHIVE_COMMAND_SPECS"]
