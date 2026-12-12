"""Parsed-dispatch safety gate for root profile authentication."""

from __future__ import annotations

from typing import TYPE_CHECKING, Never, cast

import typer

from cadrumo_client.commands.graph import CommandSpecGraph
from cadrumo_client.commands.profile_authentication import (
    ProfileAuthenticationMethod,
    ProfileAuthenticationSecrets,
    parsed_root_profile_source,
)
from cadrumo_client.commands.secret_contracts import MachineSecretVariantSpec
from cadrumo_client.commands.secure_input import (
    InputSourceIdentity,
    MachineSecretChannel,
    MachineSecretPayload,
    MachineSecretSelection,
    ProfileSecretSelection,
    compare_input_sources,
    read_machine_secret_payload,
    read_profile_secret_payload,
    select_machine_secret_channel,
    select_profile_secret_channel,
    stage_machine_secret_payload,
)
from cadrumo_client.commands.spec import CommandSpec
from cadrumo_client.commands.target import TargetResolver
from cadrumo_client.contracts.command_ports import ProfileAuthenticationPosture

from ...core.errors.hierarchy import InternalInvariantError
from .profile_authentication_policy import (
    command_needs_state_tree,
    profile_authentication_posture,
    root_profile_secret_model,
)
from .profile_connection import ProfileConnectionActivator, require_bound_profile_connection

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from uuid import UUID

    from cadrumo_client.contracts.sign_in_outcomes import ProfileLoginOutcome

    from ...application.workflow.profile_bucket_models import ProfileBucketPointer
    from .profile_session_gate import RootAuthenticator


_RESOLVED_PROFILE_TARGET_KEY = "cadrumo.resolved_profile_target"
PROFILE_CONNECTION_KEYS = frozenset(
    {
        "config_google_folder_view",
        "config_google_folder_organize",
        "config_google_probe",
        "app_quickfile",
        "app_ledger_evidence_batch",
        "app_diagnostics_run_health",
        "app_diagnostics_runs",
        "app_diagnostics_latency",
        "app_diagnostics_errors",
        "app_diagnostics_llm_usage",
        "app_ledger_llm_diagnostics",
        "app_live_borrador_100_import",
        "app_live_borrador_100_latest",
        "app_live_borrador_100_list",
        "app_live_borrador_100_view",
        "app_modelo_m036_alta",
        "app_modelo_m036_baja",
        "app_modelo_m036_modificacion",
        "app_modelo_m036_list",
        "app_modelo_m036_view",
        "app_modelo_m360_declare",
        "app_modelo_m360_list",
        "app_modelo_m360_remove",
        "config_profile_archive_export",
        "config_profile_archive_push",
        "config_profile_archive_reconcile",
        "app_review_queue",
        "app_review_view",
        "app_modelo_bindings_list",
        "app_modelo_bindings_resolve",
        "app_modelo_requires",
        "app_modelo_readiness",
        "app_ledger_evidence_attachment_queue",
        "app_ledger_evidence_attachment_view",
        "app_ledger_evidence_consent_list",
        "app_ledger_evidence_page",
        "app_ledger_evidence_review_list",
        "app_ledger_evidence_review_view",
        "app_ledger_attach",
        "app_ledger_detach",
        "config_profile_history",
        "config_profile_censo_pull",
        "config_profile_censo_show",
        "config_profile_censo_import",
        "app_live_filed_list",
        "app_live_filed_discover",
        "app_live_filed_pull",
        "app_live_filed_pull_all",
        "app_live_filed_pull_sources",
        "app_live_iva_wallet_pull",
        "app_live_iva_wallet_history",
        "app_live_iva_wallet_pull_history",
        "app_live_iva_wallet_pull_evidence",
        "app_live_notifications_pull",
        "app_live_notifications_list",
        "app_live_notifications_view",
        "app_live_notifications_latest",
        "app_live_notifications_document_pull",
        "app_live_notifications_document_view",
        "app_live_notifications_document_history",
        "app_live_expedientes_pull",
        "app_live_expedientes_list",
        "app_live_expedientes_view",
        "app_live_expedientes_latest",
        "app_live_justificante_list",
        "app_live_justificante_view",
        "app_live_justificante_pull",
        "app_live_justificante_import",
        "app_live_sync_status",
        "app_live_verify_list",
        "app_live_verify_view",
        "app_live_verify_latest",
        "app_live_verify_nif_iva",
        "app_live_verify_tgvi",
        "app_overview_pipeline",
        "app_overview_status",
        "app_overview_calendar",
        "app_overview_agenda",
        "app_overview_backlog",
        "app_overview_explain",
        "app_overview_prepare",
        "app_ledger_invoice_add",
        "app_ledger_invoice_import",
        "app_ledger_invoice_import_stream",
        "app_ledger_invoice_wizard",
        "app_ledger_bienes_inversion_list",
        "app_ledger_bienes_inversion_declare",
        "app_ledger_prorrata_list",
        "app_ledger_prorrata_declare_sector",
        "app_ledger_prorrata_elect_especial",
        "app_ledger_prorrata_elect_general",
        "app_ledger_prorrata_revoke_especial",
        "app_ledger_prorrata_seed",
        "app_ledger_prorrata_seed_sector",
        "app_ledger_prorrata_settle_sector",
        "app_ledger_prorrata_declare_gross",
        "app_ledger_prorrata_remove_gross",
        "app_ledger_retencion_soportada_attest_absence",
        "app_ledger_retencion_soportada_list",
        "app_ledger_retencion_soportada_list_absences",
        "app_ledger_retencion_soportada_record",
        "app_ledger_retencion_soportada_remove",
        "app_ledger_retencion_soportada_withdraw_absence",
        "app_ledger_prevision_social_list",
        "app_ledger_prevision_social_record",
        "app_ledger_prevision_social_remove",
        "app_ledger_operaciones_vinculadas_list",
        "app_ledger_operaciones_vinculadas_state_none",
        "app_ledger_operaciones_vinculadas_state_operation",
        "app_ledger_operaciones_vinculadas_state_turnover",
        "app_ledger_operaciones_vinculadas_withdraw_none",
        "app_ledger_operaciones_vinculadas_withdraw_operation",
        "app_ledger_operaciones_vinculadas_withdraw_turnover",
        "app_ledger_inventory_list",
        "app_ledger_inventory_create",
        "app_ledger_inventory_movement_add",
        "app_ledger_inventory_valuation_preview",
        "app_ledger_inventory_closing_authority_record",
        "app_ledger_inventory_closing_value_record",
        "app_ledger_inventory_evidence_add",
        "app_ledger_inventory_inspect",
        "app_ledger_inventory_options",
        "app_ledger_inventory_describe",
        "app_ledger_inventory_correct",
        "app_ledger_inventory_movement_claim",
        "app_ledger_inventory_movement_claim_candidates",
        "app_ledger_inventory_movement_correct",
        "app_ledger_inventory_movement_reverse",
        "app_ledger_inventory_retire",
        "app_ledger_inventory_restore",
        "app_ledger_actividad_asset_create",
        "app_ledger_actividad_asset_inspect",
        "app_ledger_actividad_asset_correct",
        "app_ledger_actividad_asset_split_acquisition",
        "app_ledger_actividad_asset_forecast",
        "app_ledger_actividad_asset_claim",
        "app_ledger_actividad_asset_filing_handoff",
        "app_ledger_actividad_asset_describe",
        "app_ledger_actividad_asset_dispose",
        "app_ledger_actividad_asset_disposal_calculate",
        "app_ledger_actividad_asset_list",
        "app_ledger_actividad_asset_plan",
        "app_ledger_actividad_asset_timeline",
        "app_ledger_actividad_asset_form_options",
        "app_ledger_actividad_asset_acquisition_candidates",
        "app_ledger_ratios_list",
        "app_ledger_ratios_set",
        "app_ledger_ratios_unset",
        "app_ledger_ratios_eligible",
        "app_ledger_ratios_validate",
        "app_ledger_invoice_duplicate",
        "app_ledger_invoice_match",
        "app_ledger_invoice_list",
        "app_ledger_invoice_preview",
        "app_ledger_invoice_view",
        "app_ledger_invoice_attach_document",
        "app_ledger_invoice_remove",
        "app_ledger_invoice_update",
        "app_ledger_import",
        "app_ledger_import_stream",
        "app_ledger_export",
        "app_ledger_link",
        "app_ledger_unlink",
        "app_ledger_add",
        "app_ledger_allocate",
        "app_ledger_classify",
        "app_ledger_rule_add",
        "app_ledger_rule_list",
        "app_ledger_rule_apply",
        "app_ledger_rule_remove",
        "app_ledger_rule_trial",
        "app_ledger_evidence_add",
        "app_ledger_evidence_add_stream",
        "app_ledger_evidence_list",
        "app_ledger_evidence_view",
        "app_ledger_evidence_update",
        "app_ledger_evidence_remove",
        "app_ledger_evidence_release",
        "app_ledger_evidence_verify",
        "app_ledger_evidence_extract",
        "app_ledger_evidence_confirm",
        "app_ledger_split",
        "app_ledger_merge",
        "app_ledger_update",
        "app_ledger_remove",
        "app_ledger_reset",
        "app_ledger_counterparty_confirm",
        "app_ledger_counterparty_view",
        "app_ledger_counterparty_withdraw",
        "app_ledger_counterparty_filing_name",
        "app_ledger_counterparty_withdraw_filing_name",
        "app_ledger_account_add",
        "app_ledger_account_list",
        "app_ledger_account_show",
        "app_ledger_account_update",
        "app_ledger_account_close",
        "app_ledger_account_remove",
        "app_ledger_account_designate",
        "app_ledger_account_undesignate",
        "app_ledger_status",
        "app_ledger_check",
        "app_ledger_preflight",
        "app_ledger_history",
        "app_ledger_view",
        "app_ledger_track",
        "app_ledger_known_values",
        "app_ledger_list",
        "app_ledger_review",
        "app_ledger_archive",
        "app_ledger_stash",
        "app_ledger_restore",
        "app_ledger_exclude",
        "app_ledger_entry_options",
        "app_ledger_split_check",
        "app_ledger_staged_check",
        "app_ledger_participation",
        "app_ledger_participation_rebuild",
        "app_modelo_work_rename",
        "app_modelo_work_report",
        "app_modelo_work_discard",
        "app_modelo_work_status",
        "app_modelo_work_history",
        "app_modelo_history",
        "app_modelo_project",
        "app_modelo_compare",
        "app_modelo_m145_create",
        "app_modelo_m145_validate",
        "app_modelo_m145_export",
        "app_modelo_m145_mark_delivered_to_payer",
        "app_modelo_m145_mark_locally_completed",
        "app_modelo_work_list",
        "app_modelo_work_create",
        "app_modelo_work_review",
        "app_modelo_work_form",
        "app_modelo_work_run",
        "app_modelo_work_run_details",
        "app_modelo_work_runs",
        "app_modelo_work_resume",
        "app_modelo_work_dependencies",
        "app_modelo_work_select",
        "app_modelo_work_revision",
        "app_modelo_work_compare_taxation",
        "app_modelo_iva_wallet_correct",
        "app_modelo_iva_wallet_balance",
        "app_modelo_iva_wallet_seed",
        "app_modelo_iva_wallet_override",
        "app_modelo_spreadsheet_push",
        "app_modelo_spreadsheet_publish",
        "app_modelo_spreadsheet_review",
        "app_modelo_spreadsheet_export",
        "app_modelo_work_preview_maritime_exemption",
        "app_modelo_work_revisions",
        "app_modelo_work_observations",
        "app_modelo_work_calculate",
        "app_modelo_work_wizard",
        "app_modelo_work_amend",
        "app_modelo_work_amend_wizard",
        "app_modelo_reconcile_list",
        "app_modelo_reconcile_export",
        "app_modelo_reconcile_import",
        "app_modelo_reconcile_pull",
        "app_modelo_filing_record_view",
        "app_modelo_filing_record_export",
        "app_modelo_filing_record_list",
        "app_modelo_filing_record_import",
        "app_modelo_filing_record_observe_local",
        "app_modelo_aggregate",
        "app_modelo_verification_report_list",
        "app_modelo_verification_report_view",
        "app_modelo_work_attest_m303_exonerado_390",
        "app_modelo_work_attest_prior_carries",
        "app_modelo_work_attest_work_income",
        "app_modelo_work_set_value",
        "app_modelo_work_override",
        "app_modelo_work_attest_no_amount",
        "app_modelo_work_attest_prior_value",
        "app_modelo_export",
        "app_modelo_export_archive_build",
        "app_modelo_work_verify",
        "app_modelo_work_report_verify",
        "app_modelo_work_accept_disagreement",
        "app_modelo_work_revoke_disagreement",
        "app_modelo_work_disagreements",
        "app_modelo_work_file",
        "config_profile_arrendamiento_add",
        "config_profile_arrendamiento_edit",
        "config_profile_arrendamiento_end",
        "config_profile_arrendamiento_list",
        "config_profile_arrendamiento_remove",
        "config_profile_inmueble_add",
        "config_profile_inmueble_edit",
        "config_profile_inmueble_list",
        "config_profile_inmueble_remove",
        "config_profile_posicion_add",
        "config_profile_posicion_edit",
        "config_profile_posicion_list",
        "config_profile_posicion_remove",
        "config_profile_ascendiente_add",
        "config_profile_ascendiente_edit",
        "config_profile_ascendiente_list",
        "config_profile_ascendiente_remove",
        "config_profile_descendiente",
        "config_profile_descendiente_add",
        "config_profile_descendiente_list",
        "config_profile_descendiente_remove",
        "config_profile_view",
        "config_profile_validate",
        "config_profile_status",
        "config_profile_plantilla_media_set",
        "config_profile_plantilla_media_list",
        "config_profile_plantilla_media_remove",
        "config_profile_edit",
        "config_profile_set_effective",
        "config_profile_add_row",
        "config_profile_edit_row",
        "config_profile_remove_row",
        "config_profile_complete_setup",
        "config_profile_finish_create",
        "config_profile_capabilities_view",
        "config_profile_capabilities_set",
    }
)


def _require_discard_confirmation(spec: CommandSpec, arguments: Mapping[str, object]) -> None:
    """Require discard confirmation."""
    if spec.key == "app_modelo_work_discard" and arguments.get("confirmed") is not True:
        from ...core.i18n.render import tr

        target_label = arguments.get("work_unit_id") or " ".join(
            str(arguments.get(key) or "?") for key in ("modelo", "year", "period")
        )
        raise typer.BadParameter(tr("cli.app.modelo.work.discard_requires_yes", work_unit_id=str(target_label)))


def _require_profile_credential_posture(
    credential_reference: UUID | None,
    method: ProfileAuthenticationMethod,
    posture: ProfileAuthenticationPosture,
    uses_profile_connection: bool,
    root: ProfileSecretSelection | None,
) -> None:
    """Require profile credential posture."""
    if credential_reference is not None:
        if method is not ProfileAuthenticationMethod.API_KEY:
            _refuse("profile_credential_ref_requires_api_key")
        if posture is not ProfileAuthenticationPosture.RESUME_FALLBACK or not uses_profile_connection:
            _refuse("profile_credential_ref_inapplicable")
    elif method is ProfileAuthenticationMethod.API_KEY:
        if root is None:
            _refuse("profile_secrets_api_key_requires_channel")
        if posture is not ProfileAuthenticationPosture.RESUME_FALLBACK or not uses_profile_connection:
            _refuse("profile_secrets_api_key_inapplicable")


def _refuse(key: str) -> Never:
    from cadrumo_client.commands.errors import CliRefusedBoundaryError

    raise CliRefusedBoundaryError(translated_message=f"cli.config.custody.errors.{key}")


def _leaf_selection(spec: CommandSpec, arguments: Mapping[str, object]) -> MachineSecretSelection | None:
    if spec.machine_secret is None:
        return None
    return select_machine_secret_channel(
        secrets_stdin=bool(arguments.get("secrets_stdin", False)),
        secrets_fd=cast("int | None", arguments.get("secrets_fd")),
    )


def preflight_sources(*, root: ProfileSecretSelection | None, leaf: MachineSecretSelection | None) -> None:
    """Require verified separation before reading either selected input."""
    if root is None or leaf is None:
        return
    root_fd, leaf_fd = root.descriptor, leaf.descriptor
    identity = InputSourceIdentity.SAME if (root_fd or 0) == (leaf_fd or 0) else compare_input_sources(root_fd, leaf_fd)
    if identity is InputSourceIdentity.DISTINCT:
        return
    if identity is InputSourceIdentity.UNVERIFIED:
        _refuse("profile_secrets_source_unverified")
    if root_fd in (None, 0) or leaf_fd in (None, 0):
        _refuse("profile_secrets_stdin_collision")
    _refuse("profile_secrets_fd_collision")


def _selected_variant(spec: CommandSpec, arguments: Mapping[str, object]) -> MachineSecretVariantSpec:
    machine = spec.machine_secret
    if machine is None:
        raise InternalInvariantError("leaf machine-secret model requested for a non-adopter")
    matches: list[MachineSecretVariantSpec] = []
    for variant in machine.variants:
        condition = variant.condition
        if condition is None:
            matches.append(variant)
            continue
        present = arguments.get(condition.option_name) is not None
        if present is (condition.presence == "present"):
            matches.append(variant)
    if len(matches) != 1:
        raise InternalInvariantError("parsed command does not select exactly one machine-secret variant")
    return matches[0]


def read_and_stage_leaf(
    *,
    spec: CommandSpec,
    arguments: Mapping[str, object],
    selection: MachineSecretSelection | None,
    resolver: TargetResolver,
) -> None:
    """Read the leaf machine secret and stage it when a selection is supplied."""
    if selection is None:
        return

    model = resolver(_selected_variant(spec, arguments).model)
    if not isinstance(model, type) or not issubclass(model, MachineSecretPayload):
        raise TypeError("leaf machine-secret model must inherit MachineSecretPayload")
    stage_machine_secret_payload(read_machine_secret_payload(model, selection=selection))


def _resolve_login_target_or_refuse(raw: str) -> ProfileBucketPointer:
    """Resolve a profile target, converting label ambiguity to the CLI refusal.

    `resolve_login_target` surfaces `ProfileLabelAmbiguousError`, a WorkflowError
    from the application layer. Left uncaught here it reaches the terminal
    boundary and renders the WORKFLOW-layer message ("... active buckets carry
    it") instead of the dedicated CLI refusal that tells the operator what to do
    ("Use the profile UUID to disambiguate").

    That exact escape was fixed once before, at the three other CLI sites that
    resolve a label -- `_config/_profile_support.resolve_profile_by_label`,
    `_profile_session_gate.normalize_ambient_profile`, and the root
    `--profile` override. This preflight is a FOURTH resolution site, introduced
    after that fix, and it did not carry the conversion, so the escape returned
    on `config profile view <label>` and `config profile validate <label>`.
    """
    from cadrumo_client.commands.errors import CliRefusedBoundaryError

    from ...application.profile_preconditions import (
        ProfileSelectionFailure,
        profile_selection_failure_verdict,
    )
    from ...application.user_profile.login_session import resolve_login_target
    from ...application.workflow.errors import ProfileLabelAmbiguousError
    from ...domain.user_profile.errors import ProfileNotFoundError
    from .common import attach_cli_policy_verdict

    try:
        return resolve_login_target(raw)
    except ProfileLabelAmbiguousError as error:
        raise attach_cli_policy_verdict(
            CliRefusedBoundaryError(
                translated_message="errors.refused.refused_profile_label_ambiguous",
            ),
            verdict=profile_selection_failure_verdict(
                ProfileSelectionFailure.AMBIGUOUS,
                requested_profile=raw,
            ),
        ) from error
    except ProfileNotFoundError as error:
        # The message already names the next step in prose ("run `aeat config
        # profile list`"), but the TYPED action was null, so the machine-readable
        # half of that guidance was missing -- and this CLI's operator is an
        # non-interactive caller, for which the prose is not actionable. The verdict is
        # attached to the existing error rather than replacing it with a
        # `CliRefusedBoundaryError`, so `REFUSED_PROFILE_NOT_FOUND` and its
        # message stay exactly as they are on the wire; only the absent
        # projection is filled. The root `--profile` override already projects
        # this same UNKNOWN verdict.
        attach_cli_policy_verdict(
            error,
            verdict=profile_selection_failure_verdict(
                ProfileSelectionFailure.UNKNOWN,
                requested_profile=raw,
            ),
        )
        raise


def _select_preflight_channels(
    ctx: typer.Context,
    *,
    spec: CommandSpec,
    arguments: Mapping[str, object],
) -> tuple[ProfileSecretSelection | None, MachineSecretSelection | None]:
    """Select both secret scopes and reject any cross-scope channel collision."""
    source = parsed_root_profile_source(ctx)
    if source.credential_reference is not None and (source.stdin or source.descriptor is not None):
        _refuse("profile_credential_ref_conflict")
    root = select_profile_secret_channel(
        profile_secrets_stdin=source.stdin,
        profile_secrets_fd=source.descriptor,
    )
    leaf = _leaf_selection(spec, arguments)
    required_stdin = {
        "app_ledger_actividad_asset_create": ("asset_stdin", "cli.app.ledger.actividad_asset.create_input_refused"),
        "config_profile_set_effective": ("fact_stdin", "cli.config.profile.set_effective.input_refused"),
    }.get(spec.key)
    if required_stdin is not None and arguments.get(required_stdin[0]) is not True:
        from cadrumo_client.commands.errors import CliRefusedBoundaryError

        raise CliRefusedBoundaryError(translated_message=required_stdin[1])
    invoice_figures_stdin = spec.key == "app_ledger_invoice_update" and arguments.get("figures_stdin") is True
    if invoice_figures_stdin and any(
        arguments.get(name) is not None
        for name in ("taxable_base", "iva_amount", "total", "retention_rate", "retention_amount", "fx_rate")
    ):
        from cadrumo_client.commands.errors import CliRefusedBoundaryError

        raise CliRefusedBoundaryError(translated_message="cli.app.ledger.invoice.update_figures_stdin_conflict")
    if (
        spec.key
        in {
            "app_ledger_evidence_add_stream",
            "app_ledger_import_stream",
            "app_ledger_invoice_import_stream",
        }
        or invoice_figures_stdin
        or required_stdin is not None
    ):
        preflight_sources(root=root, leaf=MachineSecretSelection(channel=MachineSecretChannel.STDIN))
    else:
        preflight_sources(root=root, leaf=leaf)
    return root, leaf


def _configure_root_logging(root_state: dict[str, object]) -> None:
    """Restore the parsed root logging selection before profile resolution."""
    from ...core.logging import resume_logging_configuration
    from .log_levels import LogLevel, apply_to_root_logger

    log_level = root_state.get("log_level")
    if isinstance(log_level, LogLevel):
        resume_logging_configuration()
        apply_to_root_logger(log_level)


def _resolve_root_profile_override_or_refuse(ctx: typer.Context, raw: str) -> ProfileBucketPointer:
    """Resolve the root ``--profile`` selection with the root override's typed refusal."""
    from ...domain.user_profile.errors import ProfileNotFoundError
    from .root_support import unresolved_profile_override_refusal

    if not raw.strip():
        raise unresolved_profile_override_refusal(ctx, profile=raw, blank=True)
    try:
        return _resolve_login_target_or_refuse(raw)
    except ProfileNotFoundError as error:
        raise unresolved_profile_override_refusal(ctx, profile=raw.strip(), blank=False) from error


def resolve_profile_targets(
    ctx: typer.Context,
    *,
    spec: CommandSpec,
    arguments: Mapping[str, object],
    posture: ProfileAuthenticationPosture,
    root_state: dict[str, object],
) -> tuple[str | None, str | None]:
    """Resolve command and root profile targets in their established order."""
    from .profile_session_gate import bind_profile_target, normalize_ambient_profile

    explicit_target = None
    explicit_label = None
    if spec.profile_target_parameter is not None:
        raw_target = arguments.get(spec.profile_target_parameter)
        if raw_target is not None:
            if not isinstance(raw_target, str):
                raise TypeError("profile target parameter has an invalid type")
            pointer = _resolve_login_target_or_refuse(raw_target)
            explicit_target = pointer.bucket_id
            explicit_label = pointer.label
            root_state[_RESOLVED_PROFILE_TARGET_KEY] = pointer
    if explicit_target is None and posture is not ProfileAuthenticationPosture.NOT_APPLICABLE:
        profile_override = root_state.get("profile_override")
        if isinstance(profile_override, str):
            pointer = _resolve_root_profile_override_or_refuse(ctx, profile_override)
            explicit_target = pointer.bucket_id
            explicit_label = pointer.label
            root_state[_RESOLVED_PROFILE_TARGET_KEY] = pointer
            if posture is not ProfileAuthenticationPosture.RESUME_FALLBACK:
                bind_profile_target(ctx, bucket_id=explicit_target)
        else:
            normalize_ambient_profile(ctx)
    return explicit_target, explicit_label


def diagnose_unregistered_profile(
    *, spec: CommandSpec, root: ProfileSecretSelection | None, credential_reference: bool = False
) -> bool:
    """Handle the one diagnostic that may finish dispatch before session activation."""
    if not spec.allow_unregistered_profile_diagnostic:
        return False
    from ...application.workflow.profile_bucket_scan import read_profile_bucket_by_id
    from ...core.bucket_pointer import resolve_active_bucket_id

    active = resolve_active_bucket_id()
    if active is None or read_profile_bucket_by_id(active) is not None:
        return False
    if root is not None or credential_reference:
        _refuse("profile_secrets_inapplicable")
    from ...core.storage_materialization import ensure_storage_tree

    ensure_storage_tree()
    return True


def _require_resume_target(
    root: ProfileSecretSelection | None, explicit_target: str | None, *, credential_reference: bool = False
) -> None:
    """Refuse root credentials that have no exact profile target to authenticate."""
    if (root is None and not credential_reference) or explicit_target is not None:
        return
    from ...core.bucket_pointer import resolve_active_bucket_id

    if resolve_active_bucket_id() is None:
        _refuse("profile_secrets_missing_target")


def _activate_parsed_profile_session(
    ctx: typer.Context,
    *,
    posture: ProfileAuthenticationPosture,
    root: ProfileSecretSelection | None,
    leaf: MachineSecretSelection | None,
    spec: CommandSpec,
    arguments: Mapping[str, object],
    explicit_target: str | None,
    explicit_label: str | None,
    command_path: tuple[str, ...],
    authenticate_root: RootAuthenticator,
) -> None:
    """Delegate session policy and authentication to the neutral session gate."""
    from .profile_session_gate import activate_profile_session

    if posture is not ProfileAuthenticationPosture.RESUME_FALLBACK:
        activate_profile_session(
            ctx,
            posture=posture,
            root_selection=None,
            leaf_selection=leaf,
            spec=spec,
            arguments=arguments,
            target_bucket_id=explicit_target,
            target_profile_label=explicit_label,
            command_path=command_path,
            authenticate_root=authenticate_root,
        )
        return
    _require_resume_target(root, explicit_target)
    activate_profile_session(
        ctx,
        posture=posture,
        root_selection=root,
        leaf_selection=leaf,
        spec=spec,
        arguments=arguments,
        target_bucket_id=explicit_target,
        target_profile_label=explicit_label,
        command_path=command_path,
        authenticate_root=authenticate_root,
    )


def profile_authentication_gate_uses_profile_connection(spec: CommandSpec, arguments: Mapping[str, object]) -> bool:
    """Select the profile-connection route, including commands with a local preview mode."""
    if spec.key == "config_profile_censo_import":
        return arguments.get("apply") is True
    if spec.key == "app_modelo_work_report_verify":
        return arguments.get("document_only") is not True
    return spec.key in PROFILE_CONNECTION_KEYS


def preflight_parsed_leaf(
    ctx: typer.Context,
    *,
    graph: CommandSpecGraph,
    spec: CommandSpec,
    arguments: Mapping[str, object],
    load_connection_activator: Callable[[], ProfileConnectionActivator] | None = None,
    bind_optional_profile: Callable[[typer.Context], None] | None = None,
) -> None:
    """Preflight parsed root/leaf sources, then run the ordinary root gate."""
    node = graph.node(spec.key)
    posture = profile_authentication_posture(node)
    _require_discard_confirmation(spec, arguments)
    root, leaf = _select_preflight_channels(ctx, spec=spec, arguments=arguments)
    source = parsed_root_profile_source(ctx)
    method = source.method
    credential_reference = source.credential_reference
    uses_profile_connection = profile_authentication_gate_uses_profile_connection(spec, arguments)
    _require_profile_credential_posture(credential_reference, method, posture, uses_profile_connection, root)
    if posture is not ProfileAuthenticationPosture.RESUME_FALLBACK and root is not None:
        _refuse("profile_secrets_inapplicable")
    # The secret-source refusals above are still parse-time refusals and write
    # nothing; from here on the command runs, so its storage is provisioned.
    from ...application.cli_provisioning import provision_cli_storage

    provision_cli_storage(writes_state=command_needs_state_tree(node))
    root_state = cast("dict[str, object]", ctx.find_root().ensure_object(dict))
    _configure_root_logging(root_state)
    explicit_target, explicit_label = resolve_profile_targets(
        ctx,
        spec=spec,
        arguments=arguments,
        posture=posture,
        root_state=root_state,
    )

    def authenticate(
        bucket_id: str,
        root_selection: ProfileSecretSelection,
        leaf_selection: MachineSecretSelection | None,
        spec: CommandSpec,
        arguments: Mapping[str, object],
    ) -> ProfileLoginOutcome:
        return consume_root_fallback(
            ctx,
            graph=graph,
            bucket_id=bucket_id,
            root=root_selection,
            leaf=leaf_selection,
            spec=spec,
            arguments=arguments,
        )

    from .argument_only_refusals import refuse_on_arguments_alone

    # A refusal the arguments alone settle precedes every route that depends
    # on profile state: the profile-connection gate below, as much as the
    # profile-bound write gate, would otherwise answer an unsupported modelo
    # with "no active profile". Dispatch has already opened the invocation's
    # governed-fact scope, so an argument-only parse reads the generation the
    # command itself will.
    refuse_on_arguments_alone(spec, arguments)
    if spec.key == "config_repair" and bind_optional_profile is not None:
        bind_optional_profile(ctx)
    if _activate_profile_connection_leaf(
        ctx,
        spec,
        root,
        explicit_target,
        explicit_label,
        method,
        credential_reference,
        uses_profile_connection,
        node.path[1:],
        load_connection_activator=load_connection_activator,
    ):
        return
    _activate_parsed_profile_session(
        ctx,
        posture=posture,
        root=root,
        leaf=leaf,
        spec=spec,
        arguments=arguments,
        explicit_target=explicit_target,
        explicit_label=explicit_label,
        command_path=node.path[1:],
        authenticate_root=authenticate,
    )
    _materialize_storage_for(spec)


def _materialize_storage_for(spec: CommandSpec) -> None:
    """Materialize the storage tree only for a leaf that declares it writes.

    The tree is twenty-odd directories.  Creating it unconditionally meant a
    read-only command -- ``config profile list`` most visibly -- built the whole
    topology just to report what already existed, which both contradicts its
    declared ``side_effects`` of ``none`` and makes a first run appear to have
    state it does not have.  The declaration is the same authority the census,
    write routing and help surfaces read, so the gate cannot drift from it.
    """
    # The spec invariant already ties the two together: a non-"none" write
    # route requires a "local-state" side effect, so a leaf declaring no side
    # effect provably declares no write route either.
    if spec.policy.side_effects == frozenset({"none"}):
        return
    from ...core.storage_materialization import ensure_storage_tree

    ensure_storage_tree()


def resolved_command_profile_target(ctx: typer.Context) -> ProfileBucketPointer | None:
    """Return the one graph-declared explicit target resolved by dispatch."""
    value = cast("dict[str, object]", ctx.find_root().ensure_object(dict)).get(_RESOLVED_PROFILE_TARGET_KEY)
    if value is None:
        return None
    from ...application.workflow.profile_bucket_models import ProfileBucketPointer

    if not isinstance(value, ProfileBucketPointer):
        raise TypeError("resolved command profile target has an invalid type")
    return value


def consume_root_fallback(
    ctx: typer.Context,
    *,
    bucket_id: str,
    graph: CommandSpecGraph,
    root: ProfileSecretSelection,
    leaf: MachineSecretSelection | None,
    spec: CommandSpec,
    arguments: Mapping[str, object],
) -> ProfileLoginOutcome:
    """Read all required payloads and authenticate exactly the requested profile.

    Proving that a live session now serves the profile belongs to the shared
    admission door, which applies it to every admitting branch rather than to
    this one. What stays here is the check only this caller can make: that the
    profile authenticated is the profile the invocation named.
    """
    read_and_stage_leaf(spec=spec, arguments=arguments, selection=leaf, resolver=graph.resolver)
    payload = read_profile_secret_payload(root_profile_secret_model(graph=graph), selection=root)
    passphrase = ""
    try:
        if not isinstance(payload, ProfileAuthenticationSecrets):
            raise TypeError("root profile-secret model resolved an unexpected payload type")
        if payload.profile_passphrase is None:
            _refuse("profile_secrets_method_mismatch")
        passphrase = payload.profile_passphrase.get_secret_value()
        return _authenticate_for_invocation(ctx, bucket_id=bucket_id, passphrase_callback=lambda: passphrase)
    finally:
        passphrase = ""
        del payload


def prompt_root_authentication(ctx: typer.Context, *, bucket_id: str) -> ProfileLoginOutcome:
    """Authenticate exactly ``bucket_id`` for this invocation with a passphrase typed on the terminal.

    Reached only where no session can be resumed on this host at all, so the
    prompt is the one way an interactive operator gets past the gate. The
    caller has already established that a hardened no-echo prompt is possible.
    """
    from cadrumo_client.commands.secure_input import prompt_secret_no_echo

    from ...core.i18n.render import tr

    return _authenticate_for_invocation(
        ctx,
        bucket_id=bucket_id,
        passphrase_callback=lambda: prompt_secret_no_echo(tr("cli.config.login.passphrase_prompt")),
    )


def _authenticate_for_invocation(
    ctx: typer.Context,
    *,
    bucket_id: str,
    passphrase_callback: Callable[[], str],
) -> ProfileLoginOutcome:
    from ...application.user_profile.login_session import authenticate_profile_for_invocation
    from ...domain.calculations.registry.authority import bundled_indexed_authority

    # The target named here is scoped to THIS invocation, so it must not
    # become the operator's selection. Only `config login NAME` selects.
    with bundled_indexed_authority().operation() as operation:
        outcome = authenticate_profile_for_invocation(
            name=bucket_id,
            passphrase_callback=passphrase_callback,
            profile_decode_context=operation.profile_decode_context(),
        )
    if outcome.bucket_id != bucket_id:
        raise InternalInvariantError("profile authentication did not establish the exact requested session")
    from .profile_session_gate import bind_profile_target

    bind_profile_target(ctx, bucket_id=bucket_id)
    if not outcome.session_persisted:
        from cadrumo_client.commands.profile_authentication_notice import stage_profile_session_not_persisted_notice

        stage_profile_session_not_persisted_notice()
    return outcome


__all__ = [
    "consume_root_fallback",
    "preflight_parsed_leaf",
    "prompt_root_authentication",
    "resolved_command_profile_target",
]


def _profile_status_has_no_target(
    spec: CommandSpec,
    explicit_target: str | None,
    root: ProfileSecretSelection | None,
    credential_reference: UUID | None,
) -> bool:
    """Allow empty profile status only when no explicit or active target exists."""
    if (
        spec.key == "config_profile_status"
        and explicit_target is None
        and root is None
        and credential_reference is None
    ):
        from ...core.bucket_pointer import resolve_active_bucket_id

        if resolve_active_bucket_id() is None:
            return True
    return False


def _activate_profile_connection_leaf(
    ctx: typer.Context,
    spec: CommandSpec,
    root: ProfileSecretSelection | None,
    explicit_target: str | None,
    explicit_label: str | None,
    method: ProfileAuthenticationMethod,
    credential_reference: UUID | None,
    uses_profile_connection: bool,
    command_path: tuple[str, ...],
    *,
    load_connection_activator: Callable[[], ProfileConnectionActivator] | None = None,
) -> bool:
    """Apply a profile-connection route before the ordinary session gate."""
    if diagnose_unregistered_profile(spec=spec, root=root, credential_reference=credential_reference is not None):
        return True
    if _profile_status_has_no_target(spec, explicit_target, root, credential_reference):
        return True
    if uses_profile_connection:
        from .profile_session_gate import enforce_explicit_database_route

        enforce_explicit_database_route(
            spec=spec,
            command_path=command_path,
            target_bucket_id=explicit_target,
        )
        _require_resume_target(root, explicit_target, credential_reference=credential_reference is not None)
        if explicit_target is None:
            from ...core.bucket_pointer import resolve_active_bucket_id
            from .common import common_no_active_profile_refusal

            if resolve_active_bucket_id() is None:
                raise common_no_active_profile_refusal()
        activate_connection = (
            require_bound_profile_connection if load_connection_activator is None else load_connection_activator()
        )
        activate_connection(
            ctx,
            target_bucket_id=explicit_target,
            target_profile_label=explicit_label,
            root_selection=root,
            method=method,
            credential_reference=credential_reference,
        )
        return True
    return False
