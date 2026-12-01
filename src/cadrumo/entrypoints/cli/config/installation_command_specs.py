"""Import-light production authority for the served installation act commands."""

from __future__ import annotations

from cadrumo_client.commands.execution_policies import BOOTSTRAP_DESTRUCTIVE, STATE_FREE
from cadrumo_client.commands.language_options import OUTPUT_LANGUAGE_OPTION
from cadrumo_client.commands.parameters import OptionSpec
from cadrumo_client.commands.secret_contracts import (
    MachineSecretFieldSpec,
    MachineSecretSpec,
    MachineSecretVariantSpec,
    RecoveryHandoffSpec,
)
from cadrumo_client.commands.secret_parameters import MACHINE_SECRET_FD_OPTION, MACHINE_SECRET_STDIN_OPTION
from cadrumo_client.commands.shared_contracts import (
    FLAG_VALUE,
    WHOLE_NUMBER_VALUE,
    DeferredTarget,
    LazyBinding,
    ParameterDefault,
    ResultSchemaSpec,
    SchemaState,
    TranslationKey,
    ValueContract,
)
from cadrumo_client.commands.spec import CommandSpec, InvocationSpec
from cadrumo_client.contracts.command_ports import CommandNodeKind

_SERVED = "...installation.served"

_ACT = OptionSpec(
    name="act",
    declarations=("--act",),
    value=ValueContract(DeferredTarget("cadrumo_client.contracts.installation_requests", "InstallationAct")),
    default=ParameterDefault.required(),
    help_key=TranslationKey("cli.config.installation.act_option_help"),
)
_CONFIRMED = OptionSpec(
    name="confirmed",
    declarations=("--confirmed",),
    value=FLAG_VALUE,
    default=ParameterDefault.value(False),
    help_key=TranslationKey("cli.config.installation.confirmed_help"),
    is_flag=True,
    flag_value=True,
)
_RECOVERY_HANDOFF_FD = OptionSpec(
    name="recovery_handoff_fd",
    declarations=("--recovery-handoff-fd",),
    value=WHOLE_NUMBER_VALUE,
    default=ParameterDefault.value(None),
    help_key=TranslationKey("cli.config.profile.recovery.handoff_fd_help"),
)
_RECOVERY_VERIFICATION_FD = OptionSpec(
    name="recovery_verification_fd",
    declarations=("--recovery-verification-fd",),
    value=WHOLE_NUMBER_VALUE,
    default=ParameterDefault.value(None),
    help_key=TranslationKey("cli.config.profile.recovery.verification_fd_help"),
)

_RECOVERY_HANDOFF = RecoveryHandoffSpec(
    handoff_parameter="recovery_handoff_fd",
    handoff_direction="write",
    verification_parameter="recovery_verification_fd",
    verification_direction="read",
    required_together=True,
    json_fields=("recovery_code",),
    maximum_bytes=8192,
    strict_utf8_object=True,
    duplicate_extra_missing_fields_refused=True,
    descriptors_closed=True,
    reserved_descriptors=(0, 1, 2),
    descriptors_must_differ=True,
    collides_with_parameters=("secrets_fd",),
    windows_handle_bootstrap="cadrumo_runtime.host.frontend.cli.windows_secret_bootstrap",
)

_ACT_SECRET = MachineSecretSpec(
    (
        MachineSecretVariantSpec(
            "form",
            (MachineSecretFieldSpec("form"), MachineSecretFieldSpec("passphrase")),
            DeferredTarget(".installation_cli", "InstallationActSecrets", __package__),
        ),
    )
)


def _handler(name: str) -> LazyBinding:
    return LazyBinding.available(DeferredTarget(".installation_cli", name, __package__))


def _schema(name: str, identity: str) -> ResultSchemaSpec:
    return ResultSchemaSpec(SchemaState.TARGET, DeferredTarget(_SERVED, name, __package__), identity=identity)


CONFIG_INSTALLATION_COMMAND_SPECS = (
    CommandSpec(
        "config_installation",
        "config",
        "installation",
        kind=CommandNodeKind.GROUP,
        help_key=TranslationKey("cli.config.installation.help"),
        short_help_key=None,
        invocation=InvocationSpec(no_args_is_help=True),
        parameters=(),
        policy=STATE_FREE,
        handler=None,
        result_schema=ResultSchemaSpec(SchemaState.NOT_SUPPORTED),
    ),
    CommandSpec(
        "config_installation_catalogue",
        "config_installation",
        "catalogue",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.config.installation.catalogue_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(OUTPUT_LANGUAGE_OPTION,),
        policy=STATE_FREE,
        handler=_handler("config_installation_catalogue"),
        result_schema=_schema("InstallationCatalogueV1", "config.installation.catalogue"),
    ),
    CommandSpec(
        "config_installation_act",
        "config_installation",
        "act",
        kind=CommandNodeKind.LEAF,
        help_key=TranslationKey("cli.config.installation.act_help"),
        short_help_key=None,
        invocation=InvocationSpec(context_parameter="ctx"),
        parameters=(
            _ACT,
            _CONFIRMED,
            MACHINE_SECRET_STDIN_OPTION,
            MACHINE_SECRET_FD_OPTION,
            _RECOVERY_HANDOFF_FD,
            _RECOVERY_VERIFICATION_FD,
            OUTPUT_LANGUAGE_OPTION,
        ),
        policy=BOOTSTRAP_DESTRUCTIVE,
        handler=_handler("config_installation_act"),
        result_schema=_schema("InstallationActOutcomeV1", "config.installation.act"),
        machine_secret=_ACT_SECRET,
        recovery_handoff=_RECOVERY_HANDOFF,
    ),
)


__all__ = ["CONFIG_INSTALLATION_COMMAND_SPECS"]
