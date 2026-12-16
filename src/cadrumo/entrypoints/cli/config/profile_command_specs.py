"""Import-light production authority for the config profile command family."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Final

from cadrumo_client.commands.execution_policies import (
    BOOTSTRAP_DESTRUCTIVE,
    BOOTSTRAP_WRITE,
    CALCULATION_READ,
    ENCRYPTED_DESTRUCTIVE,
    ENCRYPTED_READ,
    ENCRYPTED_WRITE,
    GOOGLE_WRITE,
    LIVE_PROFILE_WRITE,
    PROFILE_DESTRUCTIVE,
    PROFILE_READ,
    STATE_FREE,
)
from cadrumo_client.commands.parameters import ArgumentSpec, OptionSpec
from cadrumo_client.commands.secret_contracts import (
    MachineSecretChannelKind,
    MachineSecretFieldSpec,
    MachineSecretSpec,
    MachineSecretVariantSpec,
    RecoveryHandoffSpec,
)
from cadrumo_client.commands.shared_contracts import (
    FLAG_VALUE,
    PATH_VALUE,
    TEXT_VALUE,
    WHOLE_NUMBER_VALUE,
    DeferredTarget,
    LiteralValue,
    ParameterConstraint,
    ParameterDefault,
    ResultSchemaSpec,
    SchemaState,
    ValueContract,
    translation_key,
)
from cadrumo_client.commands.spec import CommandSpec, ExecutionPolicySpec, InvocationSpec
from cadrumo_client.contracts.command_ports import (
    CommandNodeKind,
    ProfileAuthenticationPosture,
)

from ....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from ....core.transport_locus import TransportLocus, TransportRole, TransportShape
from ..page_options import PAGE_OPTIONS
from .lazy_bindings import lazy_handler

if TYPE_CHECKING:
    pass

_LANG = ValueContract(DeferredTarget("....core.external_constants", "OutputLanguage", __package__))
_CAPABILITY = ValueContract(DeferredTarget("....core.capabilities", "ServiceCapability", __package__))
_TOGGLE = ValueContract(
    DeferredTarget("builtins", "str"),
    choices=("on", "off"),
)
# Registry-backed choices are supplied by the operation-scoped builder below.
# Metadata construction must stay import-pure so ``--help`` and ``--version``
# do not acquire an authority generation merely to describe the command graph.
# The static graph is not the validation boundary: create/edit handlers run the
# same flow-backed validators after acquiring their operation.  The explicit
# builder lets an operation-scoped parser/projector materialize exact choices
# when a caller needs the graph itself.
_ENTITY_TYPE_CHOICES: tuple[str, ...] = ()
_LEGAL_ENTITY_FORM_CHOICES: tuple[str, ...] = ()
_IRPF_ESTIMATION_REGIME_CHOICES: tuple[str, ...] = ()
_IRPF_ACTIVITY_INCOME_IMPUTATION_CRITERION_CHOICES: tuple[str, ...] = ()
_IRPF_SPECIAL_REGIME_CHOICES: tuple[str, ...] = ()
_FISCAL_RESIDENCY_CHOICES: tuple[str, ...] = ()
# This public wire vocabulary is shown by the import-pure command graph.  The
# operation-scoped profile flow remains the validation authority; its registry
# projection supplies the same values when the handler runs.  Keeping the
# metavar here lets ``config profile create --help`` describe this closed input
# without opening an authority generation merely to render help.
_SITUACION_FAMILIAR_METAVAR: Final = (
    "<casado|pareja_hecho_registrada|pareja_hecho_no_registrada|soltero|separado_divorciado>"
)


# Every dynamically resolved handler module is named here as a WHOLE dotted path.
# The path used to be built with an f-string, which meant no static reader -- grep,
# the import-boundary checker, or a dead-code sweep -- could see the edge, so all of
# these modules read as orphaned while backing live verbs. A wrong key now raises
# at spec-build time instead of failing lazily on first invocation.
_HANDLER_MODULES: Final[dict[str, str]] = {
    "_archive_cli": ".archive_commands",
    "_ascendiente": ".ascendiente",
    "archive_reconcile": ".archive_reconcile",
    "_bucket_history": ".profile_history_commands",
    "_capabilities_cli": ".capability_commands",
    "_censo_transport": ".censo_commands",
    "_complete_setup_cli": ".profile_setup_commands",
    "_descendiente": ".descendiente",
    "_profile_creation_finish": ".profile_creation_finish_commands",
    "_google": ".google",
    "_manager_dispatch": ".profile_commands",
    "_plantilla_media": ".plantilla_media",
    "_profile_delete": ".profile_delete_commands",
    "_profile_effective": ".profile_effective_commands",
    "_profile_inspect": ".profile_inspect_commands",
    "_profile_repeatable_row": ".profile_row_commands",
    "restore_cli": ".restore_cli",
}


def _schema(module: str, name: str, identity: str) -> ResultSchemaSpec:
    return ResultSchemaSpec(SchemaState.TARGET, DeferredTarget(module, name, __package__), identity=identity)


def _option(
    name: str,
    declarations: tuple[str, ...],
    value: ValueContract,
    help_key: str,
    *,
    required: bool = False,
    default: LiteralValue | tuple[LiteralValue, ...] = None,
    flag: bool = False,
    multiple: bool = False,
    constraint: ParameterConstraint = ParameterConstraint(),
    machine_secret_channel: MachineSecretChannelKind | None = None,
    transport_locus: TransportLocus = TransportLocus.NONE,
    transport_shape: TransportShape = TransportShape.NOT_APPLICABLE,
    transport_role: TransportRole = TransportRole.NOT_APPLICABLE,
) -> OptionSpec:
    return OptionSpec(
        name,
        declarations,
        value,
        ParameterDefault.required() if required else ParameterDefault.value(default),
        translation_key(help_key),
        is_flag=flag,
        flag_value=True if flag else None,
        multiple=multiple,
        constraint=constraint,
        machine_secret_channel=machine_secret_channel,
        transport_locus=transport_locus,
        transport_shape=transport_shape,
        transport_role=transport_role,
    )


_LANGUAGE = _option(
    "output_language", ("--output-language", "--language"), _LANG, "cli.config.auth.output_language_help"
)
_PLANTILLA_MEDIA_STATE = ValueContract(
    DeferredTarget("....domain.user_profile.plantilla_media", "PlantillaMediaState", __package__),
)


def _argument(name: str, value: ValueContract, help_key: str, *, required: bool = True) -> ArgumentSpec:
    return ArgumentSpec(
        name,
        value,
        ParameterDefault.required() if required else ParameterDefault.value(None),
        translation_key(help_key),
    )


def _group(key: str, parent: str, token: str, help_key: str) -> CommandSpec:
    return CommandSpec(
        key,
        parent,
        token,
        CommandNodeKind.GROUP,
        translation_key(help_key),
        None,
        InvocationSpec(no_args_is_help=True),
        (),
        STATE_FREE,
        None,
        ResultSchemaSpec(SchemaState.NOT_SUPPORTED),
    )


def _leaf(
    key: str,
    parent: str,
    token: str,
    help_key: str,
    module: str,
    handler: str,
    schema_module: str,
    schema_name: str,
    policy: ExecutionPolicySpec,
    parameters: tuple[ArgumentSpec | OptionSpec, ...] = (),
    machine_secret: MachineSecretSpec | None = None,
    *,
    recovery_handoff: RecoveryHandoffSpec | None = None,
    profile_target_parameter: str | None = None,
    profile_authentication: ProfileAuthenticationPosture = ProfileAuthenticationPosture.NOT_APPLICABLE,
) -> CommandSpec:
    return CommandSpec(
        key,
        parent,
        token,
        CommandNodeKind.LEAF,
        translation_key(help_key),
        None,
        InvocationSpec(context_parameter="ctx"),
        parameters,
        policy,
        lazy_handler(_HANDLER_MODULES, module, handler),
        _schema(
            schema_module,
            schema_name,
            f"{parent.replace('_', '.')}.{token.replace('-', '_')}",
        ),
        machine_secret=machine_secret,
        recovery_handoff=recovery_handoff,
        profile_target_parameter=profile_target_parameter,
        profile_authentication=profile_authentication,
    )


def _plantilla_media_leaf(
    token: str,
    handler: str,
    help_key: str,
    policy: ExecutionPolicySpec,
    parameters: tuple[ArgumentSpec | OptionSpec, ...],
) -> CommandSpec:
    """Build one ``plantilla-media`` leaf under its own ``plantilla_media`` identity.

    :func:`_leaf` derives the identity from the parent key, which would split
    the subject's name into ``plantilla.media``.
    """
    return CommandSpec(
        f"config_profile_plantilla_media_{token}",
        "config_profile_plantilla_media",
        token,
        CommandNodeKind.LEAF,
        translation_key(help_key),
        None,
        InvocationSpec(context_parameter="ctx"),
        parameters,
        policy,
        lazy_handler(_HANDLER_MODULES, "_plantilla_media", handler),
        _schema(
            "..config_plantilla_media_payloads",
            "ConfigProfilePlantillaMediaResult",
            f"config.profile.plantilla_media.{token}",
        ),
    )


_PAYLOADS = "cadrumo_client.commands.payloads"
_PAYLOADS_ARCHIVE_RECONCILE = ".archive_reconcile_results"
_PAYLOADS_ARCHIVE_PUSH = ".archive_push_results"
_CONFIG = "..config"
#: Both wizard result schemas are defined in this module. The package
#: namespace above it is inert and re-exports nothing, so naming the package
#: leaves the spec pointing at an attribute that does not exist.
_WIZARD = "....application.wizard.results"

_WIZARD_CONFIRM_FIELDS = frozenset(
    {
        "new-entity-first-two-profit-periods",
        "pago-fraccionado-art-40-3-elected",
        "irpf-codigo-comercio-accounting",
        "iva-roi-enrolled",
        "iva-oss-enrolled",
        "iva-group-member-enrolled",
        "iva-group-dominant-entity-enrolled",
        "iva-sii-enrolled",
        "iva-redeme-enrolled",
        "iva-intracommunity-operations-exceed-50000-eur",
        "iva-cash-accounting-regime-enrolled",
        "iva-voluntary-sii-enrolled",
        "iva-hydrocarbon-deposit-advance-payment-deduction-entitled",
        "enrollment-large-company",
        "enrollment-public-administration-budget-gt-6000000",
        "spouse-non-resident-irpf",
        "spouse-eu-eea-resident",
        "family-descendants-eu-eea-deduction",
        "family-minor-children-in-unit",
        "family-convive-con-otro-progenitor",
        "has-employees",
        "pays-professionals-with-retencion",
        "art109-activity-income-withholding-ge-70pct",
        "pays-rent-with-retencion",
        "pays-capital-income-with-retencion",
        "does-intracomunitario",
        "third-party-transactions-above-347-threshold",
        "bienes-extranjero-above-threshold",
        "monedas-virtuales-extranjero-above-threshold",
        "premio-loteria-gravamen-especial-sin-retencion",
        "llm-vision",
        "google-export",
    }
)
_WIZARD_CHECKBOX_FIELDS = frozenset({"irpf-income-categories"})
_WIZARD_FIELDS = (
    "output-language",
    "entity-type",
    "legal-entity-form",
    "tax-id",
    "name",
    "surnames",
    "legal-name",
    "fiscal-residency",
    "country-of-fiscal-residence",
    "representante-fiscal-nif",
    "representante-fiscal-nombre",
    "tax-residence-jurisdiction-scope",
    "tax-residence-ccaa",
    "address-postcode",
    "irpf-income-categories",
    "activity",
    "activity-start-date",
    "incn-prior-12-months",
    "new-entity-first-two-profit-periods",
    "pago-fraccionado-art-40-3-elected",
    "iva-regime",
    "iva-m303-regime-composition",
    "iva-roi-enrolled",
    "iva-oss-enrolled",
    "iva-group-member-enrolled",
    "iva-group-dominant-entity-enrolled",
    "iva-sii-enrolled",
    "iva-redeme-enrolled",
    "iva-intracommunity-operations-exceed-50000-eur",
    "iva-cash-accounting-regime-enrolled",
    "iva-voluntary-sii-enrolled",
    "iva-hydrocarbon-deposit-advance-payment-deduction-entitled",
    "enrollment-large-company",
    "enrollment-public-administration-budget-gt-6000000",
    "taxation-type",
    "taxpayer-sex",
    "taxpayer-marital-status",
    "situacion-familiar",
    "taxpayer-marriage-date",
    "taxpayer-birth-date",
    "taxpayer-disability-grade",
    "taxpayer-death-date",
    "spouse-tax-id",
    "spouse-name",
    "spouse-surnames",
    "spouse-birth-date",
    "spouse-sex",
    "spouse-disability-grade",
    "spouse-non-resident-irpf",
    "spouse-eu-eea-resident",
    "spouse-eu-eea-country",
    "family-descendants-eu-eea-deduction",
    "family-minor-children-in-unit",
    "family-convive-con-otro-progenitor",
    "has-employees",
    "pays-professionals-with-retencion",
    "art109-activity-income-withholding-ge-70pct",
    "art109-activity-income-withholding-year",
    "pays-rent-with-retencion",
    "pays-capital-income-with-retencion",
    "modelo-111-no-retenciones-periods",
    "modelo-115-no-relevant-payment-periods",
    "irpf-estimation-regime",
    "irpf-activity-income-imputation-criterion",
    "irpf-activity-income-imputation-year",
    "irpf-codigo-comercio-accounting",
    "irpf-special-regime",
    "irpf-special-regime-start-date",
    "does-intracomunitario",
    "third-party-transactions-above-347-threshold",
    "bienes-extranjero-above-threshold",
    "monedas-virtuales-extranjero-above-threshold",
    "premio-loteria-gravamen-especial-sin-retencion",
    "premio-loteria-gravamen-especial-trimestres",
    "llm-vision",
    "google-export",
)


#: Wizard axes whose answer validator accepts the enum's exact member value and
#: nothing else, so the closed set can be declared at the Typer boundary and click
#: renders it on a parse failure. ``iva-regime`` is deliberately absent: its
#: validator upper-cases the token before constructing the enum, so it accepts
#: lowercase input a Choice would refuse.
_WIZARD_ENUM_FIELDS: dict[str, ValueContract] = {
    "entity-type": ValueContract(DeferredTarget("builtins", "str"), choices=_ENTITY_TYPE_CHOICES),
    "legal-entity-form": ValueContract(DeferredTarget("builtins", "str"), choices=_LEGAL_ENTITY_FORM_CHOICES),
    "irpf-estimation-regime": ValueContract(DeferredTarget("builtins", "str"), choices=_IRPF_ESTIMATION_REGIME_CHOICES),
    "irpf-activity-income-imputation-criterion": ValueContract(
        DeferredTarget("builtins", "str"), choices=_IRPF_ACTIVITY_INCOME_IMPUTATION_CRITERION_CHOICES
    ),
    "irpf-special-regime": ValueContract(DeferredTarget("builtins", "str"), choices=_IRPF_SPECIAL_REGIME_CHOICES),
    "fiscal-residency": ValueContract(DeferredTarget("builtins", "str"), choices=_FISCAL_RESIDENCY_CHOICES),
}


def _wizard_option(field_key: str) -> OptionSpec:
    name = field_key.replace("-", "_")
    help_key = f"wizard.setup.flags.{field_key}.help"
    if field_key == "output-language":
        # The profile's stored preference, not only this invocation's language,
        # so it is optional and an empty value clears it -- the contract every
        # optional text flag has. An enum type refuses the empty value at parse
        # time, before that contract can apply. The handler validates any
        # non-empty token against the same language set.
        return replace(
            _option(name, ("--output-language",), TEXT_VALUE, help_key),
            metavar=f"<{'|'.join(SUPPORTED_OUTPUT_LANGUAGES)}>",
        )
    if field_key in _WIZARD_CONFIRM_FIELDS:
        return _option(
            name,
            (f"--{field_key}", f"--no-{field_key}"),
            FLAG_VALUE,
            help_key,
            flag=True,
        )
    if field_key in _WIZARD_CHECKBOX_FIELDS:
        return _option(name, (f"--{field_key}",), TEXT_VALUE, help_key, default=(), multiple=True)
    if field_key == "situacion-familiar":
        return replace(
            _option(name, (f"--{field_key}",), TEXT_VALUE, help_key),
            metavar=_SITUACION_FAMILIAR_METAVAR,
        )
    enum_contract = _WIZARD_ENUM_FIELDS.get(field_key)
    if enum_contract is not None:
        return _option(name, (f"--{field_key}",), enum_contract, help_key)
    return _option(name, (f"--{field_key}",), TEXT_VALUE, help_key)


_WIZARD_BASE_PARAMETERS: tuple[ArgumentSpec | OptionSpec, ...] = (
    _argument("profile_name", TEXT_VALUE, "cli.config.setup.profile_name_help", required=False),
    _option("quiet", ("--quiet",), FLAG_VALUE, "cli.config.setup.quiet_help", default=False, flag=True),
    _option(
        "accept_defaults",
        ("--accept-defaults",),
        FLAG_VALUE,
        "cli.config.setup.accept_defaults_help",
        default=False,
        flag=True,
    ),
    # Modelo 111 requires an explicit declaration, but this is deliberately
    # not a wizard question: a wizard confirm has to choose a default and
    # cannot honestly distinguish an unasked question from an explicit no.
    # Keep the narrow attestation on the same scripted create/edit boundary,
    # with both spellings carrying an actual boolean rather than an absence.
    _option(
        "colegio_concertado",
        ("--colegio-concertado", "--no-colegio-concertado"),
        FLAG_VALUE,
        "cli.config.setup.colegio_concertado_help",
        flag=True,
    ),
    *(_wizard_option(token) for token in _WIZARD_FIELDS),
)
_WIZARD_CREATE_PARAMETERS = (
    *_WIZARD_BASE_PARAMETERS,
    _option(
        "secrets_stdin",
        ("--secrets-stdin",),
        FLAG_VALUE,
        "cli.config.custody.secrets_stdin_help",
        default=False,
        flag=True,
        machine_secret_channel=MachineSecretChannelKind.STDIN,
    ),
    _option(
        "secrets_fd",
        ("--secrets-fd",),
        WHOLE_NUMBER_VALUE,
        "cli.config.custody.secrets_fd_help",
        machine_secret_channel=MachineSecretChannelKind.FILE_DESCRIPTOR,
    ),
)
_NONE_OPTION = _option(
    "none",
    ("--none",),
    FLAG_VALUE,
    "cli.config.profile.household.none_flag_help",
    default=False,
    flag=True,
)
PROFILE_COMMAND_SPECS = (
    _group("config_profile", "config", "profile", "cli.config.profile.help"),
    _group("config_profile_archive", "config_profile", "archive", "cli.config.profile.archive.help"),
    _group("config_profile_capabilities", "config_profile", "capabilities", "cli.config.profile.capabilities.help"),
    _group("config_profile_ascendiente", "config_profile", "ascendiente", "cli.config.profile.ascendiente.help"),
    _group("config_profile_censo", "config_profile", "censo", "cli.config.profile.censo.help"),
    CommandSpec(
        "config_profile_descendiente",
        "config_profile",
        "descendiente",
        CommandNodeKind.GROUP,
        translation_key("cli.config.profile.descendiente.help"),
        None,
        InvocationSpec(
            invoke_without_command=True,
            context_parameter="ctx",
            terminal_behavior="executable",
        ),
        (_LANGUAGE,),
        ENCRYPTED_READ,
        lazy_handler(_HANDLER_MODULES, "_descendiente", "descendiente_door"),
        _schema(
            "..config_descendiente_payloads",
            "ConfigProfileDescendienteListResult",
            "config.profile.descendiente",
        ),
    ),
    _leaf(
        "config_profile_add_row",
        "config_profile",
        "add-row",
        "cli.config.profile.add_row.help",
        "_profile_repeatable_row",
        "profile_add_row",
        _PAYLOADS,
        "ConfigProfileAddRowResult",
        ENCRYPTED_WRITE,
        (
            _argument("section", TEXT_VALUE, "cli.config.profile.add_row.section_help"),
            _option(
                "value",
                ("--value",),
                TEXT_VALUE,
                "cli.config.profile.add_row.value_help",
                required=True,
                multiple=True,
            ),
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_edit_row",
        "config_profile",
        "edit-row",
        "cli.config.profile.edit_row.help",
        "_profile_repeatable_row",
        "profile_edit_row",
        _PAYLOADS,
        "ConfigProfileRowChangeResult",
        ENCRYPTED_WRITE,
        (
            _argument("section", TEXT_VALUE, "cli.config.profile.row.section_help"),
            _argument("row", TEXT_VALUE, "cli.config.profile.row.row_help"),
            _option("value", ("--value",), TEXT_VALUE, "cli.config.profile.edit_row.value_help", multiple=True),
            _option("clear", ("--clear",), TEXT_VALUE, "cli.config.profile.edit_row.clear_help", multiple=True),
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_remove_row",
        "config_profile",
        "remove-row",
        "cli.config.profile.remove_row.help",
        "_profile_repeatable_row",
        "profile_remove_row",
        _PAYLOADS,
        "ConfigProfileRowChangeResult",
        ENCRYPTED_WRITE,
        (
            _argument("section", TEXT_VALUE, "cli.config.profile.row.section_help"),
            _argument("row", TEXT_VALUE, "cli.config.profile.row.row_help"),
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_archive_export",
        "config_profile_archive",
        "export",
        "cli.config.profile.archive.export_help",
        "_archive_cli",
        "archive_export",
        _PAYLOADS,
        "ConfigProfileArchiveExportResult",
        BOOTSTRAP_WRITE,
        (
            _argument("name", TEXT_VALUE, "cli.config.profile.archive.export_name_help", required=False),
            _option(
                "output",
                ("--output",),
                PATH_VALUE,
                "cli.config.profile.archive.export_out_help",
                required=True,
                constraint=ParameterConstraint(dir_okay=False, writable=True),
                transport_locus=TransportLocus.LOCAL_OUT,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_archive_push",
        "config_profile_archive",
        "push",
        "cli.config.profile.archive.push_help",
        "_google",
        "profile_archive_push",
        _PAYLOADS_ARCHIVE_PUSH,
        "ProfileArchivePushResult",
        GOOGLE_WRITE,
        (
            _option("namespace_filter", ("--namespace",), TEXT_VALUE, "cli.config.profile.archive.push_namespace_help"),
            _option(
                "limit",
                ("--limit",),
                WHOLE_NUMBER_VALUE,
                "cli.config.profile.archive.push_limit_help",
                constraint=ParameterConstraint(minimum=1),
            ),
            _option(
                "dry_run",
                ("--dry-run/--no-dry-run",),
                FLAG_VALUE,
                "cli.config.profile.archive.push_dry_run_help",
                default=False,
                flag=True,
            ),
        ),
    ),
    _leaf(
        "config_profile_archive_reconcile",
        "config_profile_archive",
        "reconcile",
        "cli.config.profile.archive.reconcile_help",
        "archive_reconcile",
        "profile_archive_reconcile",
        _PAYLOADS_ARCHIVE_RECONCILE,
        "ProfileBundleReconcileResult",
        PROFILE_DESTRUCTIVE,
        (_LANGUAGE,),
    ),
    _leaf(
        "config_profile_archive_inspect",
        "config_profile_archive",
        "inspect",
        "cli.config.profile.archive.inspect_help",
        "_archive_cli",
        "archive_inspect",
        _PAYLOADS,
        "ConfigProfileArchiveInspectResult",
        PROFILE_READ,
        (
            _option(
                "file",
                ("--file",),
                PATH_VALUE,
                "cli.config.profile.archive.inspect_path_help",
                required=True,
                constraint=ParameterConstraint(exists=True, dir_okay=False),
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_capabilities_view",
        "config_profile_capabilities",
        "view",
        "cli.config.profile.capabilities.view_help",
        "_capabilities_cli",
        "capabilities_view",
        f"{_CONFIG}.capabilities_payloads",
        "CapabilitiesViewResult",
        ENCRYPTED_READ,
    ),
    _leaf(
        "config_profile_capabilities_set",
        "config_profile_capabilities",
        "set",
        "cli.config.profile.capabilities.set_help",
        "_capabilities_cli",
        "capabilities_set",
        f"{_CONFIG}.capabilities_payloads",
        "CapabilitySetResult",
        ENCRYPTED_WRITE,
        (
            _argument("capability", _CAPABILITY, "cli.config.profile.capabilities.capability_help"),
            _argument("state", _TOGGLE, "cli.config.profile.capabilities.state_help"),
        ),
    ),
    _leaf(
        "config_profile_censo_import",
        "config_profile_censo",
        "import",
        "cli.config.profile.censo.import_help",
        "_censo_transport",
        "censo_import",
        f"{_CONFIG}.censo_results",
        "CensoFileIngestResult",
        ENCRYPTED_WRITE,
        (
            _option(
                "file",
                ("--file",),
                PATH_VALUE,
                "cli.config.profile.censo.file_option_help",
                required=True,
                constraint=ParameterConstraint(exists=True, dir_okay=False),
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            _option("apply", ("--apply",), FLAG_VALUE, "cli.config.profile.censo.apply_help", default=False, flag=True),
        ),
    ),
    _leaf(
        "config_profile_censo_pull",
        "config_profile_censo",
        "pull",
        "cli.config.profile.censo.pull_help",
        "_censo_transport",
        "censo_pull",
        f"{_CONFIG}.censo_results",
        "CensoPullResult",
        LIVE_PROFILE_WRITE,
        (
            _option(
                "apply",
                ("--apply",),
                FLAG_VALUE,
                "cli.config.profile.censo.pull_apply_help",
                default=False,
                flag=True,
            ),
            _option(
                "configure_auth",
                ("--configure-auth",),
                FLAG_VALUE,
                "cli.censo_auth.configure_help",
                default=False,
                flag=True,
            ),
        ),
    ),
    _leaf(
        "config_profile_censo_show",
        "config_profile_censo",
        "show",
        "cli.config.profile.censo.show_help",
        "_censo_transport",
        "censo_show",
        f"{_CONFIG}.censo_results",
        "CensoStoredResult",
        ENCRYPTED_READ,
        (),
    ),
    _leaf(
        "config_profile_complete_setup",
        "config_profile",
        "complete-setup",
        "cli.config.profile.complete_setup.help",
        "_complete_setup_cli",
        "profile_complete_setup",
        f"{_CONFIG}.profile_setup_results",
        "ProfileCompleteSetupResult",
        ENCRYPTED_WRITE,
    ),
    _leaf(
        "config_profile_create",
        "config_profile",
        "create",
        "cli.config.profile.create_help",
        "_manager_dispatch",
        "profile_create",
        _WIZARD,
        "ConfigProfileCreateResult",
        BOOTSTRAP_WRITE,
        _WIZARD_CREATE_PARAMETERS,
        MachineSecretSpec(
            (
                MachineSecretVariantSpec(
                    "passphrase",
                    (
                        MachineSecretFieldSpec("passphrase"),
                        MachineSecretFieldSpec("passphrase_confirmation"),
                    ),
                    DeferredTarget(
                        ".scripted_registration",
                        "ProfileCreationSecrets",
                        __package__,
                    ),
                ),
            )
        ),
    ),
    _leaf(
        "config_profile_delete",
        "config_profile",
        "delete",
        "cli.config.profile.delete.help",
        "_profile_delete",
        "config_profile_delete",
        _PAYLOADS,
        "ConfigProfileDeleteResult",
        BOOTSTRAP_DESTRUCTIVE,
        (
            _argument("name", TEXT_VALUE, "cli.config.profile.delete.name_help"),
            _option("yes", ("--yes",), FLAG_VALUE, "cli.config.profile.delete.yes_help", default=False, flag=True),
            _option(
                "expected_profile_id",
                ("--expected-profile-id",),
                TEXT_VALUE,
                "cli.config.profile.delete.expected_profile_id_help",
                default=None,
            ),
            _option(
                "expected_digest",
                ("--expected-digest",),
                TEXT_VALUE,
                "cli.config.profile.delete.expected_digest_help",
                default=None,
            ),
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_ascendiente_add",
        "config_profile_ascendiente",
        "add",
        "cli.config.profile.ascendiente.add_help",
        "_ascendiente",
        "ascendiente_add",
        "..config_ascendiente_payloads",
        "ConfigProfileAscendienteAddResult",
        ENCRYPTED_WRITE,
        (
            _option(
                "ascendiente",
                ("--ascendiente",),
                TEXT_VALUE,
                "cli.config.profile.ascendiente.add_flag_help",
                multiple=True,
            ),
            _NONE_OPTION,
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_ascendiente_edit",
        "config_profile_ascendiente",
        "edit",
        "cli.config.profile.ascendiente.edit_help",
        "_ascendiente",
        "ascendiente_edit",
        "..config_ascendiente_payloads",
        "ConfigProfileAscendienteEditResult",
        ENCRYPTED_WRITE,
        (
            _argument("index", WHOLE_NUMBER_VALUE, "cli.config.profile.ascendiente.edit_index_help"),
            _option(
                "ascendiente",
                ("--ascendiente",),
                TEXT_VALUE,
                "cli.config.profile.ascendiente.edit_flag_help",
                multiple=True,
            ),
            _option(
                "clear",
                ("--clear",),
                TEXT_VALUE,
                "cli.config.profile.ascendiente.edit_clear_help",
                multiple=True,
            ),
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_ascendiente_list",
        "config_profile_ascendiente",
        "list",
        "cli.config.profile.ascendiente.list_help",
        "_ascendiente",
        "ascendiente_list",
        "..config_ascendiente_payloads",
        "ConfigProfileAscendienteListResult",
        ENCRYPTED_READ,
        (_LANGUAGE,),
    ),
    _leaf(
        "config_profile_ascendiente_remove",
        "config_profile_ascendiente",
        "remove",
        "cli.config.profile.ascendiente.remove_help",
        "_ascendiente",
        "ascendiente_remove",
        "..config_ascendiente_payloads",
        "ConfigProfileAscendienteRemoveResult",
        ENCRYPTED_DESTRUCTIVE,
        (_argument("index", WHOLE_NUMBER_VALUE, "cli.config.profile.ascendiente.remove_index_help"), _LANGUAGE),
    ),
    _leaf(
        "config_profile_descendiente_add",
        "config_profile_descendiente",
        "add",
        "cli.config.profile.descendiente.add_help",
        "_descendiente",
        "descendiente_add",
        "..config_descendiente_payloads",
        "ConfigProfileDescendienteAddResult",
        ENCRYPTED_WRITE,
        (
            _option(
                "descendiente",
                ("--descendiente",),
                TEXT_VALUE,
                "cli.config.profile.descendiente.add_flag_help",
                multiple=True,
            ),
            _NONE_OPTION,
            _LANGUAGE,
        ),
    ),
    _leaf(
        "config_profile_descendiente_list",
        "config_profile_descendiente",
        "list",
        "cli.config.profile.descendiente.list_help",
        "_descendiente",
        "descendiente_list",
        "..config_descendiente_payloads",
        "ConfigProfileDescendienteListResult",
        ENCRYPTED_READ,
        (_LANGUAGE,),
    ),
    _leaf(
        "config_profile_descendiente_remove",
        "config_profile_descendiente",
        "remove",
        "cli.config.profile.descendiente.remove_help",
        "_descendiente",
        "descendiente_remove",
        "..config_descendiente_payloads",
        "ConfigProfileDescendienteRemoveResult",
        ENCRYPTED_DESTRUCTIVE,
        (_argument("index", WHOLE_NUMBER_VALUE, "cli.config.profile.descendiente.remove_index_help"), _LANGUAGE),
    ),
    _group(
        "config_profile_plantilla_media",
        "config_profile",
        "plantilla-media",
        "cli.config.profile.plantilla_media.help",
    ),
    _plantilla_media_leaf(
        "set",
        "plantilla_media_set",
        "cli.config.profile.plantilla_media.set_help",
        ENCRYPTED_WRITE,
        (
            _option(
                "year",
                ("--year",),
                WHOLE_NUMBER_VALUE,
                "cli.config.profile.plantilla_media.year_help",
                required=True,
            ),
            _option(
                "average_workforce",
                ("--average-workforce",),
                TEXT_VALUE,
                "cli.config.profile.plantilla_media.average_workforce_help",
                required=True,
            ),
            _option(
                "state",
                ("--state",),
                _PLANTILLA_MEDIA_STATE,
                "cli.config.profile.plantilla_media.state_help",
                required=True,
            ),
            _LANGUAGE,
        ),
    ),
    _plantilla_media_leaf(
        "list",
        "plantilla_media_list",
        "cli.config.profile.plantilla_media.list_help",
        ENCRYPTED_READ,
        (_LANGUAGE,),
    ),
    _plantilla_media_leaf(
        "remove",
        "plantilla_media_remove",
        "cli.config.profile.plantilla_media.remove_help",
        ENCRYPTED_DESTRUCTIVE,
        (_argument("year", WHOLE_NUMBER_VALUE, "cli.config.profile.plantilla_media.remove_year_help"), _LANGUAGE),
    ),
    _leaf(
        "config_profile_edit",
        "config_profile",
        "edit",
        "cli.config.profile.edit_help",
        "_manager_dispatch",
        "profile_edit",
        _WIZARD,
        "ConfigProfileEditResult",
        ENCRYPTED_WRITE,
        _WIZARD_BASE_PARAMETERS,
    ),
    _leaf(
        "config_profile_set_effective",
        "config_profile",
        "set-effective",
        "cli.config.profile.set_effective.help",
        "_profile_effective",
        "profile_set_effective",
        f"{_CONFIG}.profile_effective_commands",
        "ProfileSetEffectiveResult",
        ENCRYPTED_WRITE,
        (
            _option(
                "fact_stdin",
                ("--fact-stdin",),
                FLAG_VALUE,
                "cli.config.profile.set_effective.fact_stdin_help",
                flag=True,
                default=False,
            ),
        ),
    ),
    _leaf(
        "config_profile_history",
        "config_profile",
        "history",
        "cli.config.profile.history_help",
        "_bucket_history",
        "profile_history",
        "..profile_history_results",
        "BucketHistoryResult",
        ENCRYPTED_READ,
        (
            _argument("profile", TEXT_VALUE, "cli.config.profile.history_bucket_id_help", required=False),
            _option(
                "event_type", ("--event-type",), TEXT_VALUE, "cli.config.profile.history_event_type_help", multiple=True
            ),
            _option("since", ("--since",), TEXT_VALUE, "cli.config.profile.history_since_help"),
            _option("until", ("--until",), TEXT_VALUE, "cli.config.profile.history_until_help"),
            _option("object_id", ("--object-id",), TEXT_VALUE, "cli.config.profile.history_object_id_help"),
            _option("actor", ("--actor",), TEXT_VALUE, "cli.config.profile.history_actor_help"),
            *PAGE_OPTIONS,
            _LANGUAGE,
        ),
        profile_target_parameter="profile",
    ),
    _leaf(
        "config_profile_archive_import",
        "config_profile_archive",
        "import",
        "cli.config.profile.archive.import_help",
        "restore_cli",
        "profile_archive_import",
        _PAYLOADS,
        "ConfigProfileArchiveImportResult",
        BOOTSTRAP_WRITE,
        (
            _argument("label", TEXT_VALUE, "cli.config.profile.archive.import_label_help"),
            _option(
                "file",
                ("--file",),
                PATH_VALUE,
                "cli.config.profile.archive.import_file_help",
                required=True,
                constraint=ParameterConstraint(exists=True),
                transport_locus=TransportLocus.LOCAL_IN,
                transport_shape=TransportShape.FILE,
                transport_role=TransportRole.PRIMARY,
            ),
            _option(
                "secrets_stdin",
                ("--secrets-stdin",),
                FLAG_VALUE,
                "cli.config.custody.secrets_stdin_help",
                default=False,
                flag=True,
                machine_secret_channel=MachineSecretChannelKind.STDIN,
            ),
            _option(
                "secrets_fd",
                ("--secrets-fd",),
                WHOLE_NUMBER_VALUE,
                "cli.config.custody.secrets_fd_help",
                machine_secret_channel=MachineSecretChannelKind.FILE_DESCRIPTOR,
            ),
            _LANGUAGE,
        ),
        MachineSecretSpec(
            (
                MachineSecretVariantSpec(
                    "passphrase",
                    (MachineSecretFieldSpec("passphrase"),),
                    DeferredTarget(".restore_cli", "RestorePassphraseSecrets", __package__),
                ),
            )
        ),
    ),
    _leaf(
        "config_profile_view",
        "config_profile",
        "view",
        "cli.config.profile.view_help",
        "_profile_inspect",
        "config_profile_view",
        _PAYLOADS,
        "ConfigProfileViewResult",
        ENCRYPTED_READ,
        (_argument("name", TEXT_VALUE, "cli.config.profile.show_name_help", required=False), _LANGUAGE),
        profile_target_parameter="name",
    ),
    _leaf(
        "config_profile_finish_create",
        "config_profile",
        "finish-create",
        "cli.config.profile.finish_create.help",
        "_profile_creation_finish",
        "config_profile_finish_create",
        f"{_CONFIG}.profile_creation_finish_results",
        "ProfileCreationFinishResult",
        ENCRYPTED_WRITE,
        (_argument("name", TEXT_VALUE, "cli.config.profile.finish_create.name_help"), _LANGUAGE),
        profile_target_parameter="name",
    ),
    _leaf(
        "config_profile_validate",
        "config_profile",
        "validate",
        "cli.config.profile.validate_help",
        "_profile_inspect",
        "config_profile_validate",
        _PAYLOADS,
        "ConfigProfileValidateResult",
        CALCULATION_READ,
        (_argument("name", TEXT_VALUE, "cli.config.profile.validate_name_help", required=False), _LANGUAGE),
        profile_target_parameter="name",
    ),
)


__all__ = ["PROFILE_COMMAND_SPECS"]
