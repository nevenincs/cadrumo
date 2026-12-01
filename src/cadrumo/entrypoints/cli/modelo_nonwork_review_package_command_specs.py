"""Declarative command specs for the modelo review package commands outside a work unit."""

from __future__ import annotations

from typing import Final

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
from .modelo_nonwork_command_spec_policies import (
    CALCULATION_WRITE,
    CRYPTO_READ,
)
from .modelo_nonwork_common_command_parameters import (
    CALCULATION_REVISION_SELECTOR_OPTIONS,
    FILING_ELECTION_OPTIONS,
)

REVIEW_PACKAGE_INPUT: Final[ArgumentSpec] = ArgumentSpec(
    name="package",
    value=ValueContract(DeferredTarget("pathlib", "Path")),
    default=ParameterDefault.required(),
    help_key=TranslationKey("cli.app.modelo.review_package.package_path_help"),
    transport_locus=TransportLocus.LOCAL_IN,
    transport_shape=TransportShape.FILE,
    transport_role=TransportRole.PRIMARY,
)

MODELO_NONWORK_REVIEW_PACKAGE_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "app_modelo_review_package_build",
        "app_modelo_review_package",
        "build",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.modelo.review_package.build_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(
            ArgumentSpec(
                name="work_unit_id",
                value=ValueContract(DeferredTarget("builtins", "str")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.modelo.review_package.work_unit_id_help"),
            ),
            *CALCULATION_REVISION_SELECTOR_OPTIONS,
            OptionSpec(
                name="output",
                declarations=("--output",),
                value=ValueContract(DeferredTarget("pathlib", "Path")),
                default=ParameterDefault.value(None),
                help_key=TranslationKey("cli.app.modelo.review_package.output_help"),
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
                help_key=TranslationKey("cli.app.modelo.review_package.revision_help"),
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
                help_key=TranslationKey("cli.app.modelo.review_package.actor_help"),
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
                help_key=TranslationKey("cli.app.modelo.review_package.notes_help"),
                multiple=False,
                is_flag=False,
                flag_value=None,
                constraint=ParameterConstraint(),
            ),
        ),
        policy=CALCULATION_WRITE,
        handler=LazyBinding.available(
            DeferredTarget(".modelo_review_package_commands", "review_package_build", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            DeferredTarget(".modelo_review_package_results", "ModeloReviewPackageBuildResult", __package__),
            identity="modelo.review_package.build",
        ),
    ),
    CommandSpec(
        "app_modelo_review_package_verify",
        "app_modelo_review_package",
        "verify",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.app.modelo.review_package.verify_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(REVIEW_PACKAGE_INPUT,),
        policy=CRYPTO_READ,
        handler=LazyBinding.available(
            DeferredTarget(".modelo_review_package_commands", "review_package_verify", __package__)
        ),
        result_schema=ResultSchemaSpec(
            SchemaState.TARGET,
            DeferredTarget(".modelo_review_package_results", "ModeloReviewPackageVerifyResult", __package__),
            identity="modelo.review_package.verify",
        ),
    ),
)

__all__ = ["MODELO_NONWORK_REVIEW_PACKAGE_COMMAND_SPECS"]
