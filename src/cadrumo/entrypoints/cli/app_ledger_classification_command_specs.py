"""Declarative command specs for the ledger classification CLI commands."""

from __future__ import annotations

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

from ...application.ledger.operator_input_contracts import (
    COUNTERPARTY_IDENTIFICATION_STATE_INPUT,
    DEDUCTION_FACT_KIND_INPUT,
    IVA_CATEGORY_INPUT,
)
from ...core.transport_locus import TransportLocus, TransportRole, TransportShape
from .app_ledger_command_spec_policies import (
    POLICY_7,
)
from .app_ledger_command_spec_support import (
    LEDGER_RENTAL_LINK_OPTIONS,
    LEDGER_SAVINGS_LINK_OPTIONS,
    boolean_flag_option,
    irpf_category_option,
    option_from_application_contract,
    optional_text_option,
)

LEDGER_CLASSIFICATION_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_ledger_classify",
        "app_ledger",
        "classify",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.ledger.classify.help"),
        short_help_key=None,
        invocation=InvocationSpec(invoke_without_command=False, no_args_is_help=False, context_parameter="ctx"),
        parameters=(
            ArgumentSpec(
                name="transaction_id",
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.ledger.classify.id_help"),
                metavar=None,
                constraint=NON_BLANK_CONSTRAINT,
                show_default=True,
                hidden=False,
            ),
            OptionSpec(
                name="classification",
                declarations=("--classification",),
                value=ValueContract(
                    DeferredTarget("...domain.transactions.enums", "BusinessClassification", __package__)
                ),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.ledger.classify.classification_help"),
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
                name="file",
                declarations=("--file",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.ledger.classify.file_help"),
                metavar=None,
                is_flag=False,
                flag_value=None,
                multiple=False,
                count=False,
                eager=False,
                constraint=ParameterConstraint(),
                show_default=True,
                hidden=False,
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            optional_text_option("business_pct", ("--business-pct",), "cli.ledger.classify.business_pct_help"),
            optional_text_option("category_id", ("--category-id",), "cli.ledger.add.category_help"),
            optional_text_option("taxable_base", ("--taxable-base",), "cli.ledger.classify.taxable_base_help"),
            optional_text_option("iva_rate", ("--iva-rate",), "cli.ledger.classify.iva_rate_help"),
            optional_text_option("iva_amount", ("--iva-amount",), "cli.ledger.classify.iva_amount_help"),
            optional_text_option("recargo_amount", ("--recargo-amount",), "cli.ledger.classify.recargo_amount_help"),
            optional_text_option(
                "taxable_base_eur", ("--taxable-base-eur",), "cli.ledger.classify.taxable_base_eur_help"
            ),
            optional_text_option("iva_amount_eur", ("--iva-amount-eur",), "cli.ledger.classify.iva_amount_eur_help"),
            optional_text_option(
                "recargo_amount_eur", ("--recargo-amount-eur",), "cli.ledger.classify.recargo_amount_eur_help"
            ),
            irpf_category_option("cli.ledger.classify.irpf_category_help"),
            optional_text_option(
                "m210_tipo_renta_code", ("--m210-tipo-renta-code",), "cli.ledger.classify.m210_tipo_renta_code_help"
            ),
            optional_text_option(
                "m210_gross_income_amount",
                ("--m210-gross-income-amount",),
                "cli.ledger.classify.m210_gross_income_amount_help",
            ),
            optional_text_option(
                "m210_applicable_rate", ("--m210-applicable-rate",), "cli.ledger.classify.m210_applicable_rate_help"
            ),
            OptionSpec(
                name="m210_payer_mode",
                declarations=("--m210-payer-mode",),
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.ledger.classify.m210_payer_mode_help"),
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
            optional_text_option("m210_payer_id", ("--m210-payer-id",), "cli.ledger.classify.m210_payer_id_help"),
            optional_text_option(
                "m210_asset_or_right_id",
                ("--m210-asset-or-right-id",),
                "cli.ledger.classify.m210_asset_or_right_id_help",
            ),
            option_from_application_contract(IVA_CATEGORY_INPUT, "cli.ledger.classify.iva_category_help"),
            optional_text_option(
                "exemption_article", ("--exemption-article",), "cli.ledger.classify.exemption_article_help"
            ),
            option_from_application_contract(DEDUCTION_FACT_KIND_INPUT, "cli.ledger.classify.deduction_fact_kind_help"),
            optional_text_option(
                "investment_asset_id",
                ("--investment-asset-id",),
                "cli.ledger.classify.investment_asset_id_help",
            ),
            optional_text_option(
                "iva_vehicle_use",
                ("--iva-vehicle-use",),
                "cli.ledger.classify.iva_vehicle_use_help",
            ),
            optional_text_option(
                "regularized_year",
                ("--regularized-year",),
                "cli.ledger.classify.regularized_year_help",
            ),
            optional_text_option(
                "counterparty_country", ("--counterparty-country",), "cli.ledger.classify.counterparty_country_help"
            ),
            option_from_application_contract(
                COUNTERPARTY_IDENTIFICATION_STATE_INPUT,
                "cli.ledger.classify.counterparty_identification_state_help",
            ),
            *LEDGER_RENTAL_LINK_OPTIONS,
            *LEDGER_SAVINGS_LINK_OPTIONS,
            optional_text_option("actor", ("--actor",), "cli.ledger.add.actor_help"),
            boolean_flag_option("reaffirm", ("--reaffirm",), "cli.ledger.classify.reaffirm_help"),
            boolean_flag_option("llm", ("--llm",), "cli.ledger.classify.llm_help"),
            boolean_flag_option("apply", ("--apply",), "cli.ledger.classify.apply_help"),
            boolean_flag_option("saturate", ("--saturate",), "cli.ledger.classify.saturate_help"),
            boolean_flag_option("read_evidence", ("--read-evidence",), "cli.ledger.classify.read_evidence_help"),
            boolean_flag_option("auto_split", ("--auto-split",), "cli.ledger.classify.auto_split_help"),
            boolean_flag_option("reject", ("--reject",), "cli.ledger.classify.reject_help"),
            optional_text_option("reason", ("--reason",), "cli.ledger.classify.reason_help"),
        ),
        policy=POLICY_7,
        handler=LazyBinding.available(DeferredTarget(".ledger_commands", "ledger_classify", __package__)),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            target=DeferredTarget(".ledger_results", "LedgerClassifyResult", __package__),
            identity="ledger.classify",
        ),
    ),
)

__all__ = ["LEDGER_CLASSIFICATION_COMMAND_SPECS"]
"""Authored CommandSpec declarations for the ledger classification surface."""
"""Authored CommandSpec declarations for the ledger classification surface."""
