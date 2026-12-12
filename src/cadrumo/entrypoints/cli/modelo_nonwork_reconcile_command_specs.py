"""Declarative command specs for modelo reconciliation commands outside a work unit."""

from __future__ import annotations

from typing import Final

from cadrumo_client.commands.parameters import ArgumentSpec, OptionSpec
from cadrumo_client.commands.shared_contracts import (
    FLAG_VALUE,
    PATH_VALUE,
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
from .modelo_nonwork_command_spec_policies import (
    BROWSER_MODEL_WRITE,
    MODEL_HANDOFF,
    MODEL_READ,
    MODEL_WRITE,
)
from .modelo_nonwork_common_command_parameters import (
    optional_text_argument,
    optional_text_option,
    optional_whole_number_option,
)
from .page_options import PAGE_OPTIONS

RECONCILE_TARGET_PARAMETERS: Final[tuple[ArgumentSpec | OptionSpec, ...]] = (
    optional_text_argument("work_unit_id", "cli.app.modelo.reconcile.work_unit_id_help"),
    optional_text_option("modelo", ("--modelo",), "cli.app.modelo.work.modelo_help"),
    optional_whole_number_option("year", ("--year",), "cli.app.modelo.work.year_help"),
    optional_text_option("period", ("--period",), "cli.app.modelo.work.period_help"),
    optional_text_option("revision", ("--revision",), "cli.app.modelo.work.revision_help"),
    optional_text_option("bucket_id", ("--bucket-id",), "cli.app.modelo.work.bucket_id_help"),
    optional_text_option(
        "calculation_revision", ("--calculation-revision",), "cli.app.modelo.reconcile.calculation_revision_help"
    ),
    optional_text_option("actor", ("--by",), "cli.app.modelo.work.actor_help"),
)

MODELO_NONWORK_RECONCILE_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_modelo_reconcile_export",
        "app_modelo_reconcile",
        "export",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.modelo.reconcile.export_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(
            OptionSpec(
                name="output",
                declarations=("--output",),
                value=PATH_VALUE,
                default=ParameterDefault.required(),
                help_key=TranslationKey("cli.app.modelo.spreadsheet.export.output_help"),
                transport_locus=TransportLocus.LOCAL_OUT,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            optional_text_option("event_id", ("--event-id",), "cli.app.modelo.reconcile.export_event_id_help"),
            optional_text_option(
                "work_unit_id", ("--work-unit-id",), "cli.app.modelo.reconcile.export_work_unit_id_help"
            ),
            OptionSpec(
                name="all_history",
                declarations=("--all-history",),
                value=FLAG_VALUE,
                default=ParameterDefault.value(False),
                help_key=TranslationKey("cli.app.modelo.reconcile.export_all_help"),
                is_flag=True,
                flag_value=True,
            ),
            OptionSpec(
                name="replace_existing",
                declarations=("--replace",),
                value=FLAG_VALUE,
                default=ParameterDefault.value(False),
                help_key=TranslationKey("cli.app.modelo.export.replace_help"),
                is_flag=True,
                flag_value=True,
            ),
        ),
        policy=MODEL_WRITE,
        handler=LazyBinding.available(
            DeferredTarget(".reconciliation_export_cli", "export_reconciliation_cli", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            DeferredTarget(".reconciliation_export_cli", "ReconciliationWorkbookResult", __package__),
            identity="modelo.reconcile.export",
        ),
    ),
    CommandSpec(
        "app_modelo_reconcile_pull",
        "app_modelo_reconcile",
        "pull",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.modelo.reconcile.pull_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(
            *RECONCILE_TARGET_PARAMETERS,
            OptionSpec(
                name="source",
                declarations=("--source",),
                value=ValueContract(
                    DeferredTarget(
                        "...application.modelo.reconciliation_evidence_kind",
                        "ModeloReconciliationEvidenceKind",
                        __package__,
                    )
                ),
                default=ParameterDefault.value("justificante"),
                help_key=TranslationKey("cli.app.modelo.reconcile.source_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
            ),
        ),
        policy=BROWSER_MODEL_WRITE,
        handler=LazyBinding.available(DeferredTarget(".modelo_reconcile_commands", "reconcile_pull_verb", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            DeferredTarget(".modelo_reconcile_results", "ModeloReconcileResult", __package__),
            identity="modelo.reconcile.pull",
        ),
    ),
    CommandSpec(
        "app_modelo_reconcile_import",
        "app_modelo_reconcile",
        "import",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.modelo.reconcile.import_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(
            RECONCILE_TARGET_PARAMETERS[0],
            OptionSpec(
                name="file",
                declarations=("--file",),
                value=ValueContract(DeferredTarget("pathlib", "Path")),
                default=ParameterDefault.required(),
                help_key=TranslationKey("cli.app.modelo.reconcile.file_path_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            *RECONCILE_TARGET_PARAMETERS[1:],
            OptionSpec(
                name="kind",
                declarations=("--kind",),
                value=ValueContract(
                    DeferredTarget(
                        "...application.modelo.reconciliation_evidence_kind",
                        "ModeloReconciliationEvidenceKind",
                        __package__,
                    )
                ),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.modelo.reconcile.file_kind_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
            ),
        ),
        policy=MODEL_HANDOFF,
        handler=LazyBinding.available(DeferredTarget(".modelo_reconcile_commands", "reconcile_file_verb", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            DeferredTarget(".modelo_reconcile_results", "ModeloReconcileResult", __package__),
            identity="modelo.reconcile.import",
        ),
    ),
    CommandSpec(
        "app_modelo_reconcile_list",
        "app_modelo_reconcile",
        "list",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.modelo.reconcile.list_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(
            optional_text_option(
                "work_unit_id", ("--work-unit-id",), "cli.app.modelo.reconcile.list_work_unit_id_help"
            ),
            *PAGE_OPTIONS,
        ),
        policy=MODEL_READ,
        handler=LazyBinding.available(DeferredTarget(".modelo_reconcile_commands", "reconcile_list_verb", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            DeferredTarget(".modelo_results_m036", "ModeloReconciliationHistoryResult", __package__),
            identity="modelo.reconcile.list",
        ),
    ),
)

__all__ = ["MODELO_NONWORK_RECONCILE_COMMAND_SPECS"]
"""Authored CommandSpec declarations for the Modelo non-work reconcile family."""
"""Authored CommandSpec declarations for the Modelo non-work reconcile family."""
