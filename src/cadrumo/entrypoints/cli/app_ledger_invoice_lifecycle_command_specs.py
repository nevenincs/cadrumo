"""Declarative command specs for the ledger invoice lifecycle CLI commands."""

from __future__ import annotations

from typing import Final

from cadrumo_client.commands.parameters import ArgumentSpec, OptionSpec
from cadrumo_client.commands.shared_contracts import (
    NON_BLANK_CONSTRAINT,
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

from ...application.ledger.operator_input_contracts import NOTES_INPUT
from ...core.transport_locus import TransportLocus, TransportRole, TransportShape
from .app_ledger_command_spec_policies import (
    POLICY_2,
    POLICY_4,
    POLICY_5,
    POLICY_9,
)
from .app_ledger_command_spec_support import (
    boolean_flag_option,
    option_from_application_contract,
    optional_text_option,
    required_text_argument,
)
from .app_ledger_invoice_common_command_parameters import (
    DECLARED_FX_RATE_OPTION,
    INVOICE_INTAKE_WIZARD_CORE_OPTIONS,
    INVOICE_INTAKE_WIZARD_TRAILING_OPTIONS,
    INVOICE_LIFECYCLE_METADATA_OPTIONS,
    INVOICE_RECTIFICATION_OPTIONS,
    INVOICE_RECTIFICATION_PERIOD_OPTIONS,
    OPTIONAL_IVA_CATEGORY_OPTION,
    STATED_IVA_AMOUNT_OPTION,
    STATED_TOTAL_OPTION,
)
from .page_options import PAGE_OPTIONS

REQUIRED_INVOICE_ID_ARGUMENT: Final[ArgumentSpec] = ArgumentSpec(
    name="invoice_id",
    value=ValueContract(DeferredTarget("builtins", "str")),
    default=ParameterDefault.required(),
    help_key=TranslationKey("cli.app.ledger.invoice.invoice_id_help"),
    metavar=None,
    constraint=NON_BLANK_CONSTRAINT,
    show_default=True,
    hidden=False,
)

LEDGER_INVOICE_LIFECYCLE_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_ledger_invoice_attach_document",
        "app_ledger_invoice",
        "attach-document",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.attach_document_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            REQUIRED_INVOICE_ID_ARGUMENT,
            ArgumentSpec(
                name="source_path",
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.required(),
                help_key=TranslationKey("cli.app.ledger.invoice.attach_document_source_help"),
                metavar=None,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
        ),
        policy=POLICY_4,
        handler=LazyBinding.available(
            DeferredTarget(".ledger_business_invoice_commands", "invoice_attach_document", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(
                ".ledger_catalogue_invoice_results", "CatalogueInvoiceDocumentAttachPayload", __package__
            ),
            identity="ledger.invoice.attach_document",
        ),
    ),
    CommandSpec(
        "app_ledger_invoice_detach_document",
        "app_ledger_invoice",
        "detach-document",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.detach_document_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            REQUIRED_INVOICE_ID_ARGUMENT,
            required_text_argument(
                "attachment_id", "cli.app.ledger.invoice.detach_document_attachment_help", non_blank=True
            ),
        ),
        policy=POLICY_4,
        handler=LazyBinding.available(
            DeferredTarget(".ledger_business_invoice_commands", "invoice_detach_document", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(
                ".ledger_catalogue_invoice_results", "CatalogueInvoiceDocumentDetachPayload", __package__
            ),
            identity="ledger.invoice.detach_document",
        ),
    ),
    CommandSpec(
        "app_ledger_invoice_list",
        "app_ledger_invoice",
        "list",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.list_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            OptionSpec(
                name="kind",
                declarations=("--kind",),
                value=ValueContract(DeferredTarget("...domain.iva.schema", "InvoiceKind", __package__)),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.ledger.invoice.kind_help"),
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
            *PAGE_OPTIONS,
        ),
        policy=POLICY_5,
        handler=LazyBinding.available(DeferredTarget(".ledger_business_invoice_commands", "invoice_list", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_catalogue_invoice_results", "CatalogueInvoiceListResult", __package__),
            identity="ledger.invoice.list",
        ),
    ),
    CommandSpec(
        "app_ledger_invoice_match",
        "app_ledger_invoice",
        "match",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.match_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            OptionSpec(
                name="invoice_id",
                declarations=("--invoice-id",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.ledger.invoice.match_invoice_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                constraint=NON_BLANK_CONSTRAINT,
                show_default=True,
                hidden=False,
            ),
            OptionSpec(
                name="transaction_id",
                declarations=("--transaction-id",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.ledger.invoice.match_transaction_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                constraint=NON_BLANK_CONSTRAINT,
                show_default=True,
                hidden=False,
            ),
            OptionSpec(
                name="staged",
                declarations=("--staged",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(()),
                help_key=TranslationKey("cli.app.ledger.invoice.match_staged_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=True,
                count=False,
                eager=False,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
            ),
            OptionSpec(
                name="judge",
                declarations=("--judge",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(()),
                help_key=TranslationKey("cli.app.ledger.invoice.match_judge_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=True,
                count=False,
                eager=False,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
            ),
        ),
        policy=POLICY_5,
        handler=LazyBinding.available(DeferredTarget(".invoice_match_commands", "invoice_match", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_results", "LedgerInvoiceMatchEnvelope", __package__),
            identity="ledger.invoice.match",
        ),
    ),
    CommandSpec(
        "app_ledger_invoice_remove",
        "app_ledger_invoice",
        "remove",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.remove_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            REQUIRED_INVOICE_ID_ARGUMENT,
            OptionSpec(
                name="yes",
                declarations=("--yes",),
                value=ValueContract(DeferredTarget("builtins", "bool")),
                default=ParameterDefault.value(False),
                help_key=TranslationKey("cli.app.ledger.invoice.yes_help"),
                metavar=None,
                is_flag=True,
                flag_value=True,
                multiple=False,
                count=False,
                eager=False,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
            ),
        ),
        policy=POLICY_9,
        handler=LazyBinding.available(
            DeferredTarget(".ledger_business_invoice_commands", "invoice_remove", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_catalogue_invoice_results", "CatalogueInvoiceRemovePayload", __package__),
            identity="ledger.invoice.remove",
        ),
    ),
    CommandSpec(
        "app_ledger_invoice_update",
        "app_ledger_invoice",
        "update",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.update_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            REQUIRED_INVOICE_ID_ARGUMENT,
            OptionSpec(
                name="counterparty_name",
                declarations=("--counterparty-name",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=None,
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
            OptionSpec(
                name="counterparty_country",
                declarations=("--counterparty-country",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=None,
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
            option_from_application_contract(NOTES_INPUT, None),
            OPTIONAL_IVA_CATEGORY_OPTION,
            *INVOICE_LIFECYCLE_METADATA_OPTIONS,
            *INVOICE_RECTIFICATION_OPTIONS,
            *INVOICE_RECTIFICATION_PERIOD_OPTIONS,
            DECLARED_FX_RATE_OPTION,
            optional_text_option(
                "taxable_base", ("--taxable-base",), "cli.app.ledger.invoice.update_taxable_base_help"
            ),
            optional_text_option("iva_rate", ("--iva-rate",), "cli.app.ledger.invoice.update_iva_rate_help"),
            STATED_IVA_AMOUNT_OPTION,
            STATED_TOTAL_OPTION,
            boolean_flag_option(
                "figures_stdin", ("--figures-stdin",), "cli.app.ledger.invoice.update_figures_stdin_help"
            ),
        ),
        policy=POLICY_4,
        handler=LazyBinding.available(
            DeferredTarget(".ledger_business_invoice_commands", "invoice_update", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_catalogue_invoice_results", "CatalogueInvoiceUpdatePayload", __package__),
            identity="ledger.invoice.update",
        ),
    ),
    CommandSpec(
        "app_ledger_invoice_view",
        "app_ledger_invoice",
        "view",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.view_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(REQUIRED_INVOICE_ID_ARGUMENT,),
        policy=POLICY_5,
        handler=LazyBinding.available(DeferredTarget(".ledger_business_invoice_commands", "invoice_view", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_catalogue_invoice_results", "CatalogueInvoiceViewResult", __package__),
            identity="ledger.invoice.view",
        ),
    ),
    CommandSpec(
        "app_ledger_invoice_wizard",
        "app_ledger_invoice",
        "wizard",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.ledger.invoice.wizard_help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            INVOICE_INTAKE_WIZARD_CORE_OPTIONS[0],
            OptionSpec(
                name="counterparty_nif",
                declarations=("--counterparty-nif",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.required(),
                help_key=None,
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
            *INVOICE_INTAKE_WIZARD_CORE_OPTIONS[1:],
            *INVOICE_LIFECYCLE_METADATA_OPTIONS,
            *INVOICE_RECTIFICATION_OPTIONS,
            *INVOICE_RECTIFICATION_PERIOD_OPTIONS,
            INVOICE_INTAKE_WIZARD_TRAILING_OPTIONS[0],
            OPTIONAL_IVA_CATEGORY_OPTION,
            INVOICE_INTAKE_WIZARD_TRAILING_OPTIONS[1],
        ),
        policy=POLICY_2,
        handler=LazyBinding.available(
            DeferredTarget(".ledger_business_invoice_commands", "invoice_wizard", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_catalogue_invoice_results", "CatalogueInvoiceWizardResult", __package__),
            identity="ledger.invoice.wizard",
        ),
    ),
)

__all__ = ["LEDGER_INVOICE_LIFECYCLE_COMMAND_SPECS"]
"""Authored CommandSpec declarations for the ledger invoice lifecycle surface."""
"""Authored CommandSpec declarations for the ledger invoice lifecycle surface."""
