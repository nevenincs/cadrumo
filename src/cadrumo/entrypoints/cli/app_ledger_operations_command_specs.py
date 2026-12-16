"""Declarative command specs for the ledger operations CLI commands."""

from __future__ import annotations

from dataclasses import replace

from cadrumo_client.commands.parameters import OptionSpec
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
from cadrumo_client.commands.spec import CommandSpec
from cadrumo_client.contracts.command_ports import CommandNodeKind

from ...core.transport_locus import TransportLocus, TransportRole, TransportShape
from .app_ledger_command_spec_policies import (
    POLICY_1,
    POLICY_2,
    POLICY_4,
    POLICY_5,
    POLICY_10,
)
from .app_ledger_command_spec_support import (
    EVIDENCE_ACTOR_OPTION,
    EVIDENCE_TRANSACTION_ID_ARGUMENT,
    GROUP_INVOCATION,
    LEAF_INVOCATION,
    LEDGER_ACTOR_OPTION,
    NO_RESULT_SCHEMA,
    OPTIONAL_PERIOD_OPTION,
    OPTIONAL_YEAR_OPTION,
    blank_default_text_option,
    boolean_flag_option,
    optional_text_option,
    repeatable_text_option,
    required_text_argument,
)
from .page_options import PAGE_OPTIONS

LEDGER_OPERATIONS_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_ledger_counterparty",
        "app_ledger",
        "counterparty",
        kind=CommandNodeKind.GROUP,
        help_key=TranslationKey("cli.app.ledger.counterparty.group_help"),
        short_help_key=None,
        invocation=GROUP_INVOCATION,
        parameters=(),
        policy=POLICY_1,
        handler=None,
        result_schema=NO_RESULT_SCHEMA,
    ),
    CommandSpec(
        "app_ledger_detach",
        "app_ledger",
        "detach",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.ledger.detach.help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            required_text_argument("transaction_id", "cli.ledger.detach.id_help", non_blank=True),
            repeatable_text_option(
                "attachment_ids", ("--attachment-id",), "cli.ledger.detach.attachment_help", non_blank=True
            ),
            optional_text_option("actor", ("--actor",), "cli.ledger.detach.actor_help"),
        ),
        policy=POLICY_4,
        handler=LazyBinding.available(DeferredTarget(".ledger_lifecycle_cli", "ledger_detach", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_results", "LedgerDetachResult", __package__),
            identity="ledger.detach",
        ),
    ),
    CommandSpec(
        "app_ledger_evidence",
        "app_ledger",
        "evidence",
        kind=CommandNodeKind.GROUP,
        help_key=TranslationKey("cli.app.ledger.evidence.group_help"),
        short_help_key=None,
        invocation=GROUP_INVOCATION,
        parameters=(),
        policy=POLICY_1,
        handler=None,
        result_schema=NO_RESULT_SCHEMA,
    ),
    CommandSpec(
        "app_ledger_exclude",
        "app_ledger",
        "exclude",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.ledger.exclude.help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            EVIDENCE_TRANSACTION_ID_ARGUMENT,
            blank_default_text_option("reason", ("--reason",), "cli.ledger.exclude.reason_help"),
            boolean_flag_option("yes", ("--yes",), "cli.ledger.exclude.yes_help"),
            EVIDENCE_ACTOR_OPTION,
        ),
        policy=POLICY_4,
        handler=LazyBinding.available(DeferredTarget(".ledger_lifecycle_cli", "ledger_exclude", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_results", "LedgerExcludeResult", __package__),
            identity="ledger.exclude",
        ),
    ),
    CommandSpec(
        "app_ledger_export",
        "app_ledger",
        "export",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.ledger.export.help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            OptionSpec(
                name="output",
                declarations=("--output",),
                value=ValueContract(DeferredTarget("pathlib", "Path")),
                default=ParameterDefault.required(),
                help_key=TranslationKey("cli.ledger.export.output_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
                transport_locus=TransportLocus.LOCAL_OUT,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            OptionSpec(
                name="export_kind",
                declarations=("--export-format",),
                value=ValueContract(
                    DeferredTarget("...application.export.tabular", "ExportSerializationFormat", __package__)
                ),
                default=ParameterDefault.value("csv"),
                help_key=TranslationKey("cli.ledger.export.format_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
            ),
            boolean_flag_option("include_inactive", ("--include-inactive",), "cli.ledger.export.include_inactive_help"),
            OPTIONAL_PERIOD_OPTION,
            OPTIONAL_YEAR_OPTION,
            boolean_flag_option("every_period", ("--every-period",), "cli.ledger.export.every_period_help"),
            LEDGER_ACTOR_OPTION,
        ),
        policy=POLICY_10,
        handler=LazyBinding.available(DeferredTarget(".ledger_export_commands", "ledger_export", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_interchange_results", "LedgerExportPayload", __package__),
            identity="ledger.export",
        ),
    ),
    CommandSpec(
        "app_ledger_history",
        "app_ledger",
        "history",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.ledger.history.help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            required_text_argument("transaction_id", "cli.ledger.history.id_help", non_blank=True),
            boolean_flag_option(
                "include_split_siblings",
                ("--include-split-siblings",),
                "cli.ledger.history.include_split_siblings_help",
            ),
            *PAGE_OPTIONS,
        ),
        policy=POLICY_5,
        handler=LazyBinding.available(DeferredTarget(".ledger_read_commands", "ledger_history", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_results", "LedgerHistoryResult", __package__),
            identity="ledger.history",
        ),
    ),
    CommandSpec(
        "app_ledger_import",
        "app_ledger",
        "import",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.ledger.import.help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            OptionSpec(
                name="file",
                declarations=("--file",),
                value=ValueContract(DeferredTarget("pathlib", "Path")),
                default=ParameterDefault.required(),
                help_key=TranslationKey("cli.ledger.import.file_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                constraint=ParameterConstraint(exists=True),
                show_default=True,
                hidden=False,
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            OptionSpec(
                name="provider",
                declarations=("--provider",),
                value=ValueContract(
                    DeferredTarget("...application.ledger.actions_import", "LedgerProviderID", __package__)
                ),
                default=ParameterDefault.required(),
                help_key=TranslationKey("cli.ledger.import.provider_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
            ),
            boolean_flag_option("dry_run", ("--dry-run",), "cli.ledger.import.dry_run_help"),
            boolean_flag_option("verify", ("--verify",), "cli.ledger.import.verify_help"),
            OptionSpec(
                name="verify_source",
                declarations=("--verify-source",),
                value=ValueContract(DeferredTarget("pathlib", "Path")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.ledger.import.verify_source_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                # Checked where it is parsed, so a mistyped original names
                # itself instead of reaching the worker as a refused statement.
                constraint=ParameterConstraint(exists=True, dir_okay=False),
                show_default=True,
                hidden=False,
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.AUXILIARY,
            ),
            boolean_flag_option("verbose", ("--verbose",), "cli.ledger.import.verbose_help"),
            replace(OPTIONAL_PERIOD_OPTION, help_key=TranslationKey("cli.ledger.import.period_help")),
            replace(OPTIONAL_YEAR_OPTION, help_key=TranslationKey("cli.ledger.import.year_help")),
            optional_text_option("account", ("--account",), "cli.ledger.import.account_help"),
        ),
        policy=POLICY_2,
        handler=LazyBinding.available(DeferredTarget(".ledger_import_commands", "ledger_import", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_interchange_results", "LedgerImportPayload", __package__),
            identity="ledger.import",
        ),
    ),
    CommandSpec(
        "app_ledger_import_stream",
        "app_ledger",
        "import-stream",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.ledger.import.stream_help"),
        short_help_key=None,
        invocation=LEAF_INVOCATION,
        parameters=(
            OptionSpec(
                name="provider",
                declarations=("--provider",),
                value=ValueContract(
                    DeferredTarget("...application.ledger.import_ports", "ProtectedStatementProvider", __package__)
                ),
                default=ParameterDefault.value("csv"),
                help_key=TranslationKey("cli.ledger.import.provider_help"),
            ),
            boolean_flag_option("apply", ("--apply",), "cli.ledger.import.stream_apply_help"),
            optional_text_option(
                "source_sha256", ("--source-sha256",), "cli.ledger.import.stream_digest_help", non_blank=True
            ),
            optional_text_option("account", ("--account",), "cli.app.ledger.account.account_id_help"),
        ),
        policy=POLICY_2,
        handler=LazyBinding.available(DeferredTarget(".ledger_import_commands", "ledger_import_stream", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_interchange_results", "LedgerImportStreamPayload", __package__),
            identity="ledger.import-stream",
        ),
    ),
)

__all__ = ["LEDGER_OPERATIONS_COMMAND_SPECS"]
"""Authored CommandSpec declarations for the ledger operations surface."""
"""Authored CommandSpec declarations for the ledger operations surface."""
