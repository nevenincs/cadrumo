"""Production locale audit contracts over real YAML catalogues."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

import pytest

from cadrumo.core.i18n.render import extract_placeholders
from cadrumo.core.product_identity import (
    PRODUCT_IDENTITY,
    normalise_product_identity_references,
)
from cadrumo.entrypoints.cli.tests.cli_runner import invoke_typer_app

from ..cli import app
from ..errors import LocaleError
from ..locale_tree import flatten_leaf_values
from ..locale_yaml import locale_catalogue_source
from ..manager import LocaleManager
from ..paths import LOCALES_DIR, SRC_DIR
from ..service_catalogues import SERVICE_LOCALES_DIR

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def _catalogue_source(locale: str) -> Path:
    """Resolve one committed catalogue's source path, shard directory or flat file."""
    source = locale_catalogue_source(LOCALES_DIR, locale)
    if source is None:
        raise AssertionError(f"no committed catalogue found for locale {locale!r}")
    return source


def _committed_leaf_values(manager: LocaleManager, locale: str) -> dict[str, str | None]:
    """Read tax and service resources independently, preserving their distinct ownership."""
    leaves = flatten_leaf_values(manager.load_locale(_catalogue_source(locale)))
    service_source = locale_catalogue_source(SERVICE_LOCALES_DIR, locale)
    assert service_source is not None, f"no service catalogue found for locale {locale!r}"
    service_manager = LocaleManager(src_dir=SERVICE_LOCALES_DIR.parent, locales_dir=SERVICE_LOCALES_DIR)
    service_leaves = flatten_leaf_values(service_manager.load_locale(service_source))
    assert not leaves.keys() & service_leaves.keys(), f"{locale}: tax and service catalogue keys overlap"
    leaves.update(service_leaves)
    return leaves


_LOCALES = ("ca", "en", "es", "hu")
_PROSE_NAME_RE = re.compile(r"\bCadrumo\b")
_DISPLAY_NAME_RE = re.compile(r"\bCADRUMO\b")
_IDENTITY_HEADING_KEYS = {
    "cli.operator_surface.help.root.heading",
    "cli.root.landing.headline",
}
# Keys whose value names the product in sentence prose. A hand-maintained
# inventory is the point: a NEW key mentioning the product must be a deliberate
# addition here, not a silent one. Its cost is that a deleted key leaves a dead
# entry, which the staleness assertion below reports as itself rather than as an
# unreadable set difference.
#
# The documentation site's download link names the product too, but Hungarian
# declines it (``Cadrumót``), which the bare-name pattern does not match, so that
# key is an entry for three locales and not for the fourth.
_PROSE_KEYS = {
    "ca": {
        "desktop.signin.refused.installation_damaged",
        "operation.definition.user-profile.api-key.add.description",
        "operation.definition.user-profile.api-key.list.description",
        "errors.refused.refused_door_switch",
        "desktop.external_apps.act_add_unknown",
        "desktop.external_apps.act_invalid",
        "desktop.external_apps.act_refused",
        "desktop.external_apps.act_unavailable",
        "desktop.external_apps.act_unknown",
        "desktop.external_apps.status_off",
        "desktop.external_apps.switch",
        "operation.definition.config.google.folder.organize.description",
        "operation.definition.config.google.folder.organize.name",
        "operation.definition.config.google.probe.description",
        "operation.definition.modelo.filing_record.import.description",
        "operation.definition.modelo.observation.local.description",
        "operation.definition.modelo.work.file.description",
        "tui.installation.result.archive_inspect.summary",
        "tui.installation.result.logs.where",
        "tui.installation.result.report.version",
        "tui.installation.result.verify.refused.content",
        "tui.installation.result.verify.refused.not_cadrumo",
        "tui.installation.result.verify.valid_unpinned",
        "tui.installation.result.verify.verified",
        "tui.installation.result.verify.verified_with_later_changes",
        "mcp.cli.error.cohort_mismatch",
        "mcp.cli.error.sdk_missing",
        "mcp.notice.aeat_access_setup_remedy",
        "mcp.notice.keychain_remedy",
        "mcp.notice.person_act_remedy",
        "mcp.notice.privilege_expansion_remedy",
        "mcp.notice.profile_changed_remedy",
        "mcp.notice.sign_in_remedy",
        "mcp.tool.status.description",
        "mcp.tool.views.description",
        "adapters.google.oauth_flow.errors.profile_state_unresolved",
        "adapters.google.profile_binding.errors.no_active_profile",
        "adapters.outbound.storage.google_drive.errors.create_vault_folder_no_id",
        "adapters.outbound.storage.google_drive.errors.former_vault_folder",
        "adapters.outbound.storage.google_drive.errors.vault_folder_name_blank",
        "aggregation.modelo_232_related_party.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.errors.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.certificate_not_in_custody",
        "aggregation.prevision_social_contribution.served.design_not_bundled",
        "aggregation.prevision_social_contribution.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.indirect_match",
        "aggregation.prevision_social_contribution.served.not_certified",
        "aggregation.prevision_social_contribution.served.unplaced_clave",
        "aggregation.retencion_soportada.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada.served.certificate_not_in_custody",
        "aggregation.retencion_soportada.served.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.served.ejercicio_unsupported",
        "application.invoices.figures_preview.finding.line_rate_coverage_gap",
        "application.invoices.figures_preview.finding.rate_date_projected",
        "application.iva_wallet.decision_reason.first_period_zero_activity_start_uncontrasted",
        "application.ledger.staged_check.served.fix.derive_and_figures",
        "application.modelo.calc_diagnostic.advisory_binding_value.what",
        "application.modelo.calc_diagnostic.advisory_binding_value.what_to_do",
        "application.modelo.calc_diagnostic.calculation_screen_outdated.what",
        "application.modelo.calc_diagnostic.credit_source_disagreement.what",
        "application.modelo.calc_diagnostic.deferred_binding_source.what",
        "application.modelo.calc_diagnostic.dt12_regime_window_unverified.what_to_do",
        "application.modelo.calc_diagnostic.duplicate_binding_owner.what",
        "application.modelo.calc_diagnostic.duplicate_bound_casilla_owner.what",
        "application.modelo.calc_diagnostic.duplicate_relation_owner.what",
        "application.modelo.calc_diagnostic.inferred_retencion_rate_unmatched.what",
        "application.modelo.calc_diagnostic.inferred_retencion_sectoral_rate_unconfirmed.what",
        "application.modelo.calc_diagnostic.iva_deduction_withheld_without_document.what_to_do",
        "application.modelo.calc_diagnostic.m349_clave_inferred_from_category.what",
        "application.modelo.calc_diagnostic.operator_override_diverges_from_computed.what",
        "application.modelo.calc_diagnostic.oss_no_live_source.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence_advisory.what",
        "application.modelo.calc_diagnostic.prorrata_especial_check_unavailable.what",
        "application.modelo.calc_diagnostic.settlement_not_computed.what",
        "application.modelo.calc_diagnostic.storage_degraded.what",
        "application.modelo.calc_diagnostic.terminal_origin_mismatch.what",
        "application.modelo.calc_diagnostic.unhandled_binding_source.what",
        "application.modelo.calc_diagnostic.unresolved_binding.what",
        "application.modelo.calc_diagnostic.unresolved_derived_binding.what",
        "application.modelo.calc_diagnostic.unresolved_retencion_substrate.what",
        "application.modelo.calculation_report.local_calculation_notice",
        "application.modelo.calculation_summary.filing_recorded",
        "application.modelo.calculation_summary.footer_notice",
        "application.modelo.calculation_summary.signature_meaning",
        "application.modelo.errors.export_settlement_unsupported",
        "application.modelo.errors.external_import_source_incomplete",
        "application.modelo.errors.external_import_source_revision_mismatch",
        "application.modelo.errors.external_import_unknown_casillas",
        "application.modelo.export_archive_summary.files_filing",
        "application.modelo.findings.invoice_fingerprint_absent",
        "application.modelo.findings.invoice_fingerprint_unavailable",
        "application.modelo.findings.iva_import_document_unrecordable",
        "application.modelo.findings.iva_rectification_document_unrecordable",
        "application.modelo.findings.ledger_snapshot_membership_unavailable",
        "application.modelo.lifecycle.file_confirm_message",
        "application.modelo.work_form.finding_action.file_another_way",
        "application.modelo.work_form.finding_action.shared_box_awaits_review",
        "application.operations.error_detail.record_fault",
        "application.storage.calc_sheets.engine.guide.pull_command",
        "application.storage.calc_sheets.review.labels.external_notes_notice",
        "cli.app.live.borrador.snapshot_schema_outdated.one",
        "cli.app.live.borrador.snapshot_schema_outdated.other",
        "cli.app.modelo.export.development_file_not_accepted",
        "cli.app.modelo.filing_record.import_help",
        "cli.app.modelo.work.amend_help",
        "cli.app.modelo.work.compare_taxation_help",
        "cli.app.modelo.work.report.development_software_identity",
        "cli.config.errors.profile_session_logout_unproven",
        "cli.config.errors.profile_session_outdated",
        "cli.config.google.folder.organize_help",
        "cli.config.login.notices.session_not_persisted_logon",
        "cli.ledger.add.system_state_not_assignable",
        "cli.ledger.classify.system_state_not_assignable",
        "cli.ledger.counterparty.notices.evidence_contradicts_confirmation",
        "cli.operator_surface.help.root.paragraph_local_first",
        "common.manager.open_application",
        "common.manager.startup_closing_message",
        "common.manager.startup_closing_title",
        "common.manager.startup_failed_details",
        "common.manager.startup_failed_title",
        "common.manager.startup_other_session_message",
        "common.manager.startup_other_session_title",
        "desktop.about.open",
        "desktop.about.title",
        "desktop.about.version_row",
        "desktop.account.sign_out_hint",
        "desktop.aeat_sync.borrador_guide.lead",
        "cli.app.live.sync.app_help",
        "desktop.aeat_sync.confirm",
        "desktop.aeat_sync.results.notifications.document.capture_unknown",
        "desktop.aeat_sync.results.notifications.document.not_captured",
        "desktop.aeat_sync.results.notifications.document.unparsed",
        "desktop.google.failure.needs_sign_in",
        "desktop.google.failure.not_in_this_build",
        "desktop.profile.aeat.access.refused",
        "desktop.profile.aeat.access.unknown",
        "desktop.profile.aeat.apoderado.clear_lead",
        "desktop.profile.aeat.certificates.password_remove_lead",
        "desktop.profile.aeat.certificates.remove_lead",
        "desktop.profile.aeat.diagnostics.lead",
        "desktop.profile.aeat.session.no_session",
        "desktop.profile.aeat.session.reset_lead",
        "desktop.agent.approval_review_title",
        "desktop.agent.delete_incomplete",
        "desktop.agent.service_absent",
        "desktop.agent.service_incompatible",
        "desktop.agent.service_runtime_unavailable",
        "desktop.browser.acquiring",
        "desktop.browser.dialog.answer_failed",
        "desktop.browser.ended.refused",
        "desktop.browser.ended.session_lost",
        "desktop.browser.ended.unavailable",
        "desktop.browser.failure.file_unavailable",
        "desktop.browser.failure.invalid",
        "desktop.browser.failure.refused",
        "desktop.browser.failure.unknown",
        "desktop.browser.notice.identity_mismatch",
        "desktop.browser.publication.identity_mismatch",
        "desktop.browser.publication.kept_newer",
        "desktop.browser.publication.published",
        "desktop.browser.publication.unknown",
        "desktop.browser.publication.verification_failed",
        "desktop.calendar.coverage.applicable_window_missing",
        "desktop.calendar.coverage.registry_unmodeled",
        "desktop.declarations.read_failed",
        "desktop.docs.frame_title",
        "desktop.ledger.edit.lock.derived",
        "desktop.ledger.inspector.by.derived",
        "desktop.ledger.inspector.derive.staged",
        "desktop.ledger.inspector.model.derived",
        "desktop.ledger.stock.purchase.proofs_hint",
        "desktop.ledger.stock.purchase.totals_note",
        "desktop.ledger.withholding.document_hint",
        "desktop.ledger.withholding.file_hint",
        "desktop.logs.state_missing_detail",
        "desktop.modelo.credits.dependents_unknown",
        "desktop.navigation.refused.link",
        "desktop.navigation.refused.unknown_view",
        "desktop.profile.censo.confirm",
        "desktop.providers.local_model_remove_failed",
        "desktop.providers.refused_runtime_unavailable",
        "desktop.providers.refused_timed_out",
        "desktop.providers.sign_in_agent_stopping",
        "desktop.providers.sign_in_cancel_failed",
        "desktop.providers.sign_in_cleanup_failed",
        "desktop.providers.sign_in_host_disconnected",
        "desktop.providers.sign_in_open_failed",
        "desktop.providers.sign_in_profile_required",
        "desktop.providers.sign_in_unavailable",
        "desktop.providers.sign_in_unsupported_browser",
        "desktop.providers.sign_in_unsupported_device",
        "desktop.setup.blocked.not_in_this_build",
        "desktop.setup.failure.engine_package_damaged",
        "desktop.setup.failure.no_permission",
        "desktop.setup.failure.not_in_this_build",
        "desktop.setup.refused_browser_not_removed",
        "desktop.setup.refused_local_ai_not_removed",
        "desktop.setup.refused_model_selection_unusable",
        "desktop.setup.refused_unavailable",
        "desktop.setup.stale.program_too_old",
        "desktop.setup.state.unknown",
        "desktop.setup.title",
        "desktop.settings.archive_file_filter",
        "desktop.settings.font_default",
        "desktop.settings.language",
        "desktop.settings.language_help",
        "profile.schema.field.auth.numero_soporte.format",
        "desktop.signin.refused.installation_unavailable",
        "desktop.signin.refused.keyring_unavailable",
        "desktop.signin.refused.login_session_inactive",
        "desktop.signin.refused.login_session_none",
        "desktop.signin.refused.login_session_outside",
        "desktop.signin.refused.login_session_restarted",
        "desktop.signin.refused.login_session_several",
        "desktop.signin.refused.login_session_unreadable",
        "desktop.signin.refused.manager",
        "desktop.signin.refused.runtime_unavailable",
        "desktop.signin.title",
        "desktop.startup.failed",
        "desktop.startup.starting",
        "desktop.toast.previous_close_interrupted",
        "desktop.toast.window_failed",
        "docs.legal.index.intro",
        "docs.legal.page.intro",
        "docs.site.footer.note",
        "docs.site.link.get_cadrumo",
        "errors.auth.auth_former_product_session_state",
        "errors.internal.cli_outbound_payload_boundary",
        "errors.refused.profile_access_clock_untrusted",
        "errors.refused.profile_access_door_switched_off",
        "errors.refused.profile_access_door_unavailable",
        "errors.refused.refused_application_live_nif_iva_certificate_required",
        "errors.refused.refused_cli_operation_contract_stale",
        "errors.refused.refused_llm_contention",
        "errors.refused.refused_modelo_result_disposition_uncodified",
        "errors.refused.refused_unread_setting",
        "ledger.actividad_asset.errors.charging_infrastructure_period_not_enrolled",
        "ledger.actividad_asset.errors.electric_vehicle_period_not_enrolled",
        "ledger.actividad_asset.errors.method_not_enrolled_for_kind",
        "ledger.actividad_asset.errors.method_without_resolver",
        "ledger.actividad_asset.errors.method_without_schedule_arithmetic",
        "ledger.actividad_asset.errors.modality_not_direct_estimation",
        "ledger.actividad_asset.errors.multi_shift_not_enrolled",
        "ledger.actividad_asset.errors.parameter_not_declared",
        "ledger.actividad_asset.errors.renewable_entry_year_not_enrolled",
        "ledger.actividad_asset.errors.spousal_community_ownership_unsupported",
        "ledger.actividad_asset.errors.table_class_not_enrolled",
        "ledger.actividad_asset.errors.table_class_without_group_classification",
        "ledger.actividad_asset.errors.used_original_price_not_enrolled",
        "ledger.actividad_asset.plan_absence.edition_unavailable",
        "operation.modal.refusal.unsupported_cancellation_version",
        "operation.modal.refusal.unsupported_response_control_version",
        "tui.modelo.export.result.completeness.unverified",
        "tui.modelo.export.result.warning.completeness_unverified",
        "tui.reference.intro",
        "tui.reference.summary.auth_providers",
        "tui.reference.summary.modelos",
        "tui.reference.summary.portals",
        "tui.reference.summary.support_matrix",
        "tui.root.opening",
        "tui.root.system.quit_help",
        "tui.root.title",
        "tui.search.destination_help.operations",
        "wizard.setup.family.family-convive-con-otro-progenitor.help",
        "workspace.declarations.list.advice.applicable_window_missing",
        "workspace.declarations.list.advice.registry_unmodeled",
        "workspace.declarations.list.maybe.help",
        "workspace.declarations.list.new.refused",
        "workspace.declarations.list.unreadable.help",
        "workspace.modelo.amend.motive_help",
        "workspace.modelo.bulk_confirm.intro",
        "workspace.modelo.calculate.operator_entries_at_risk",
        "workspace.modelo.calculate.operator_entries_unknown",
        "workspace.modelo.correction.kind",
        "workspace.modelo.correction.lead",
        "workspace.modelo.editability.calculated",
        "workspace.modelo.editor.affects.not_result",
        "workspace.modelo.editor.can_change.calculated",
        "workspace.modelo.editor.rules_incomplete",
        "workspace.modelo.export.election.settlement_unsupported",
        "workspace.modelo.export.instalment.advisory",
        "workspace.modelo.filing.completeness_unverified",
        "workspace.modelo.filing.lead",
        "workspace.modelo.filing.reconciliation.work_value",
        "workspace.modelo.filing.recorded_here",
        "workspace.modelo.grid.records_unknown",
        "workspace.modelo.header.own_calculation",
        "workspace.modelo.header.result.direction_unknown_help",
        "workspace.modelo.legend.meaning.origin.calculation_failed",
        "workspace.modelo.legend.meaning.origin.default_to_confirm",
        "workspace.modelo.legend.meaning.origin.imported",
        "workspace.modelo.not_writable.computed_by_formula",
        "workspace.modelo.outcome.refused_unread",
        "workspace.modelo.outcome.request_not_accepted",
        "workspace.modelo.rate.not_grounded",
        "workspace.modelo.review.operator_entries_at_risk",
        "workspace.modelo.review.operator_entries_unknown",
        "workspace.modelo.write_hold.unresolved",
        "live.errors.year_range_outside_support_envelope",
    },
    "en": {
        "desktop.signin.refused.installation_damaged",
        "operation.definition.user-profile.api-key.add.description",
        "operation.definition.user-profile.api-key.list.description",
        "errors.refused.refused_door_switch",
        "desktop.external_apps.act_add_unknown",
        "desktop.external_apps.act_invalid",
        "desktop.external_apps.act_refused",
        "desktop.external_apps.act_unavailable",
        "desktop.external_apps.act_unknown",
        "desktop.external_apps.status_off",
        "desktop.external_apps.switch",
        "operation.definition.config.google.folder.organize.description",
        "operation.definition.config.google.folder.organize.name",
        "operation.definition.config.google.probe.description",
        "operation.definition.modelo.filing_record.import.description",
        "operation.definition.modelo.observation.local.description",
        "operation.definition.modelo.work.file.description",
        "tui.installation.result.archive_inspect.summary",
        "tui.installation.result.logs.where",
        "tui.installation.result.report.version",
        "tui.installation.result.verify.refused.content",
        "tui.installation.result.verify.refused.not_cadrumo",
        "tui.installation.result.verify.valid_unpinned",
        "tui.installation.result.verify.verified",
        "tui.installation.result.verify.verified_with_later_changes",
        "mcp.cli.error.cohort_mismatch",
        "mcp.cli.error.sdk_missing",
        "mcp.notice.aeat_access_setup_remedy",
        "mcp.notice.keychain_remedy",
        "mcp.notice.person_act_remedy",
        "mcp.notice.privilege_expansion_remedy",
        "mcp.notice.profile_changed_remedy",
        "mcp.notice.sign_in_remedy",
        "mcp.tool.status.description",
        "mcp.tool.views.description",
        "adapters.google.oauth_flow.errors.profile_state_unresolved",
        "adapters.google.profile_binding.errors.no_active_profile",
        "adapters.outbound.storage.google_drive.errors.former_vault_folder",
        "aggregation.modelo_232_related_party.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.errors.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.certificate_not_in_custody",
        "aggregation.prevision_social_contribution.served.design_not_bundled",
        "aggregation.prevision_social_contribution.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.indirect_match",
        "aggregation.prevision_social_contribution.served.not_certified",
        "aggregation.prevision_social_contribution.served.unplaced_clave",
        "aggregation.retencion_soportada.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada.served.certificate_not_in_custody",
        "aggregation.retencion_soportada.served.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.served.ejercicio_unsupported",
        "application.invoices.figures_preview.finding.line_rate_coverage_gap",
        "application.invoices.figures_preview.finding.rate_date_projected",
        "application.iva_wallet.decision_reason.first_period_zero_activity_start_uncontrasted",
        "application.ledger.staged_check.served.fix.derive_and_figures",
        "application.modelo.calc_diagnostic.advisory_binding_value.what",
        "application.modelo.calc_diagnostic.advisory_binding_value.what_to_do",
        "application.modelo.calc_diagnostic.calculation_screen_outdated.what",
        "application.modelo.calc_diagnostic.credit_source_disagreement.what",
        "application.modelo.calc_diagnostic.deferred_binding_source.what",
        "application.modelo.calc_diagnostic.dt12_regime_window_unverified.what_to_do",
        "application.modelo.calc_diagnostic.duplicate_binding_owner.what",
        "application.modelo.calc_diagnostic.duplicate_bound_casilla_owner.what",
        "application.modelo.calc_diagnostic.duplicate_relation_owner.what",
        "application.modelo.calc_diagnostic.inferred_retencion_rate_unmatched.what",
        "application.modelo.calc_diagnostic.inferred_retencion_sectoral_rate_unconfirmed.what",
        "application.modelo.calc_diagnostic.iva_deduction_withheld_without_document.what_to_do",
        "application.modelo.calc_diagnostic.m349_clave_inferred_from_category.what",
        "application.modelo.calc_diagnostic.operator_override_diverges_from_computed.what",
        "application.modelo.calc_diagnostic.oss_no_live_source.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence_advisory.what",
        "application.modelo.calc_diagnostic.prorrata_especial_check_unavailable.what",
        "application.modelo.calc_diagnostic.settlement_not_computed.what",
        "application.modelo.calc_diagnostic.storage_degraded.what",
        "application.modelo.calc_diagnostic.terminal_origin_mismatch.what",
        "application.modelo.calc_diagnostic.unhandled_binding_source.what",
        "application.modelo.calc_diagnostic.unresolved_binding.what",
        "application.modelo.calc_diagnostic.unresolved_derived_binding.what",
        "application.modelo.calc_diagnostic.unresolved_retencion_substrate.what",
        "application.modelo.calc_diagnostic_fact.prior_value_unstated",
        "application.modelo.calculation_report.local_calculation_notice",
        "application.modelo.calculation_summary.filing_recorded",
        "application.modelo.calculation_summary.footer_notice",
        "application.modelo.calculation_summary.signature_meaning",
        "application.modelo.errors.export_settlement_unsupported",
        "application.modelo.errors.external_import_source_incomplete",
        "application.modelo.errors.external_import_source_revision_mismatch",
        "application.modelo.errors.external_import_unknown_casillas",
        "application.modelo.export_archive_summary.files_filing",
        "application.modelo.findings.invoice_fingerprint_absent",
        "application.modelo.findings.invoice_fingerprint_unavailable",
        "application.modelo.findings.iva_import_document_unrecordable",
        "application.modelo.findings.iva_rectification_document_unrecordable",
        "application.modelo.findings.ledger_snapshot_membership_unavailable",
        "application.modelo.lifecycle.file_confirm_message",
        "application.modelo.projection_words.casilla_reason.m200_extincion_entidad_unsupported",
        "application.modelo.work_form.finding_action.file_another_way",
        "application.modelo.work_form.finding_action.shared_box_awaits_review",
        "application.operations.error_detail.record_fault",
        "application.storage.calc_sheets.engine.guide.pull_command",
        "application.storage.calc_sheets.review.labels.external_notes_notice",
        "cli.app.live.borrador.snapshot_schema_outdated.one",
        "cli.app.live.borrador.snapshot_schema_outdated.other",
        "cli.app.modelo.export.development_file_not_accepted",
        "cli.app.modelo.filing_record.import_help",
        "cli.app.modelo.work.amend_help",
        "cli.app.modelo.work.compare_taxation_help",
        "cli.app.modelo.work.report.development_software_identity",
        "cli.config.errors.profile_session_logout_unproven",
        "cli.config.errors.profile_session_outdated",
        "cli.config.google.folder.organize_help",
        "cli.config.login.notices.session_not_persisted_logon",
        "cli.ledger.counterparty.notices.evidence_contradicts_confirmation",
        "cli.operator_surface.help.root.paragraph_local_first",
        "common.manager.open_application",
        "common.manager.startup_closing_message",
        "common.manager.startup_closing_title",
        "common.manager.startup_failed_details",
        "common.manager.startup_failed_title",
        "common.manager.startup_other_session_message",
        "common.manager.startup_other_session_title",
        "desktop.about.open",
        "desktop.about.title",
        "desktop.about.version_row",
        "desktop.account.sign_out_hint",
        "desktop.aeat_sync.borrador_guide.lead",
        "cli.app.live.sync.app_help",
        "desktop.aeat_sync.confirm",
        "desktop.aeat_sync.results.notifications.document.capture_unknown",
        "desktop.aeat_sync.results.notifications.document.not_captured",
        "desktop.aeat_sync.results.notifications.document.unparsed",
        "desktop.google.failure.needs_sign_in",
        "desktop.google.failure.not_in_this_build",
        "desktop.profile.aeat.access.refused",
        "desktop.profile.aeat.access.unknown",
        "desktop.profile.aeat.apoderado.clear_lead",
        "desktop.profile.aeat.certificates.password_remove_lead",
        "desktop.profile.aeat.certificates.remove_lead",
        "desktop.profile.aeat.diagnostics.lead",
        "desktop.profile.aeat.session.no_session",
        "desktop.profile.aeat.session.reset_lead",
        "desktop.agent.approval_review_title",
        "desktop.agent.delete_incomplete",
        "desktop.agent.service_absent",
        "desktop.agent.service_incompatible",
        "desktop.agent.service_runtime_unavailable",
        "desktop.browser.acquiring",
        "desktop.browser.dialog.answer_failed",
        "desktop.browser.ended.refused",
        "desktop.browser.ended.session_lost",
        "desktop.browser.ended.unavailable",
        "desktop.browser.failure.file_unavailable",
        "desktop.browser.failure.invalid",
        "desktop.browser.failure.refused",
        "desktop.browser.failure.unknown",
        "desktop.browser.notice.identity_mismatch",
        "desktop.browser.publication.identity_mismatch",
        "desktop.browser.publication.kept_newer",
        "desktop.browser.publication.published",
        "desktop.browser.publication.unknown",
        "desktop.browser.publication.verification_failed",
        "desktop.calendar.coverage.applicable_window_missing",
        "desktop.calendar.coverage.registry_unmodeled",
        "desktop.declarations.read_failed",
        "desktop.docs.frame_title",
        "desktop.ledger.edit.lock.derived",
        "desktop.ledger.inspector.by.derived",
        "desktop.ledger.inspector.derive.staged",
        "desktop.ledger.inspector.model.derived",
        "desktop.ledger.stock.purchase.proofs_hint",
        "desktop.ledger.stock.purchase.totals_note",
        "desktop.ledger.withholding.document_hint",
        "desktop.ledger.withholding.file_hint",
        "desktop.logs.state_missing_detail",
        "desktop.modelo.credits.dependents_unknown",
        "desktop.navigation.refused.link",
        "desktop.navigation.refused.unknown_view",
        "desktop.profile.censo.confirm",
        "desktop.providers.local_model_remove_failed",
        "desktop.providers.refused_runtime_unavailable",
        "desktop.providers.refused_timed_out",
        "desktop.providers.sign_in_agent_stopping",
        "desktop.providers.sign_in_cancel_failed",
        "desktop.providers.sign_in_cleanup_failed",
        "desktop.providers.sign_in_host_disconnected",
        "desktop.providers.sign_in_open_failed",
        "desktop.providers.sign_in_profile_required",
        "desktop.providers.sign_in_unavailable",
        "desktop.providers.sign_in_unsupported_browser",
        "desktop.providers.sign_in_unsupported_device",
        "desktop.setup.blocked.not_in_this_build",
        "desktop.setup.failure.engine_package_damaged",
        "desktop.setup.failure.no_permission",
        "desktop.setup.failure.not_in_this_build",
        "desktop.setup.refused_browser_not_removed",
        "desktop.setup.refused_local_ai_not_removed",
        "desktop.setup.refused_model_selection_unusable",
        "desktop.setup.refused_unavailable",
        "desktop.setup.stale.program_too_old",
        "desktop.setup.state.unknown",
        "desktop.setup.title",
        "desktop.settings.archive_file_filter",
        "desktop.settings.font_default",
        "desktop.settings.language",
        "desktop.settings.language_help",
        "profile.schema.field.auth.numero_soporte.format",
        "desktop.signin.refused.installation_unavailable",
        "desktop.signin.refused.keyring_unavailable",
        "desktop.signin.refused.login_session_inactive",
        "desktop.signin.refused.login_session_none",
        "desktop.signin.refused.login_session_outside",
        "desktop.signin.refused.login_session_restarted",
        "desktop.signin.refused.login_session_several",
        "desktop.signin.refused.login_session_unreadable",
        "desktop.signin.refused.manager",
        "desktop.signin.refused.runtime_unavailable",
        "desktop.signin.title",
        "desktop.startup.failed",
        "desktop.startup.starting",
        "desktop.toast.previous_close_interrupted",
        "desktop.toast.window_failed",
        "docs.legal.index.intro",
        "docs.legal.page.intro",
        "docs.site.footer.note",
        "docs.site.link.get_cadrumo",
        "errors.auth.auth_former_product_session_state",
        "errors.internal.cli_outbound_payload_boundary",
        "errors.refused.profile_access_clock_untrusted",
        "errors.refused.profile_access_door_switched_off",
        "errors.refused.profile_access_door_unavailable",
        "errors.refused.refused_application_live_nif_iva_certificate_required",
        "errors.refused.refused_cli_operation_contract_stale",
        "errors.refused.refused_llm_contention",
        "errors.refused.refused_modelo_result_disposition_uncodified",
        "errors.refused.refused_unread_setting",
        "ledger.actividad_asset.errors.charging_infrastructure_period_not_enrolled",
        "ledger.actividad_asset.errors.electric_vehicle_period_not_enrolled",
        "ledger.actividad_asset.errors.method_not_enrolled_for_kind",
        "ledger.actividad_asset.errors.method_without_resolver",
        "ledger.actividad_asset.errors.method_without_schedule_arithmetic",
        "ledger.actividad_asset.errors.modality_not_direct_estimation",
        "ledger.actividad_asset.errors.multi_shift_not_enrolled",
        "ledger.actividad_asset.errors.parameter_not_declared",
        "ledger.actividad_asset.errors.renewable_entry_year_not_enrolled",
        "ledger.actividad_asset.errors.spousal_community_ownership_unsupported",
        "ledger.actividad_asset.errors.table_class_not_enrolled",
        "ledger.actividad_asset.errors.table_class_without_group_classification",
        "ledger.actividad_asset.errors.used_original_price_not_enrolled",
        "ledger.actividad_asset.plan_absence.edition_unavailable",
        "operation.modal.refusal.unsupported_cancellation_version",
        "operation.modal.refusal.unsupported_response_control_version",
        "tui.modelo.export.result.completeness.unverified",
        "tui.modelo.export.result.warning.completeness_unverified",
        "tui.reference.intro",
        "tui.reference.summary.auth_providers",
        "tui.reference.summary.modelos",
        "tui.reference.summary.portals",
        "tui.reference.summary.support_matrix",
        "tui.root.opening",
        "tui.root.system.quit_help",
        "tui.root.title",
        "tui.search.destination_help.operations",
        "wizard.setup.family.family-convive-con-otro-progenitor.help",
        "workspace.declarations.list.advice.applicable_window_missing",
        "workspace.declarations.list.advice.registry_unmodeled",
        "workspace.declarations.list.maybe.help",
        "workspace.declarations.list.new.refused",
        "workspace.declarations.list.unreadable.help",
        "workspace.modelo.amend.motive_help",
        "workspace.modelo.bulk_confirm.intro",
        "workspace.modelo.calculate.operator_entries_at_risk",
        "workspace.modelo.calculate.operator_entries_unknown",
        "workspace.modelo.correction.kind",
        "workspace.modelo.correction.lead",
        "workspace.modelo.editability.calculated",
        "workspace.modelo.editor.affects.not_result",
        "workspace.modelo.editor.can_change.calculated",
        "workspace.modelo.editor.rules_incomplete",
        "workspace.modelo.export.election.settlement_unsupported",
        "workspace.modelo.export.instalment.advisory",
        "workspace.modelo.filing.completeness_unverified",
        "workspace.modelo.filing.lead",
        "workspace.modelo.filing.reconciliation.work_value",
        "workspace.modelo.filing.recorded_here",
        "workspace.modelo.grid.records_unknown",
        "workspace.modelo.header.own_calculation",
        "workspace.modelo.header.result.direction_unknown_help",
        "workspace.modelo.legend.meaning.origin.calculation_failed",
        "workspace.modelo.legend.meaning.origin.default_to_confirm",
        "workspace.modelo.legend.meaning.origin.imported",
        "workspace.modelo.not_writable.computed_by_formula",
        "workspace.modelo.outcome.refused_unread",
        "workspace.modelo.outcome.request_not_accepted",
        "workspace.modelo.rate.not_grounded",
        "workspace.modelo.review.operator_entries_at_risk",
        "workspace.modelo.review.operator_entries_unknown",
        "workspace.modelo.write_hold.unresolved",
        "live.errors.year_range_outside_support_envelope",
    },
    "es": {
        "desktop.signin.refused.installation_damaged",
        "operation.definition.user-profile.api-key.add.description",
        "operation.definition.user-profile.api-key.list.description",
        "errors.refused.refused_door_switch",
        "desktop.external_apps.act_add_unknown",
        "desktop.external_apps.act_invalid",
        "desktop.external_apps.act_refused",
        "desktop.external_apps.act_unavailable",
        "desktop.external_apps.act_unknown",
        "desktop.external_apps.status_off",
        "desktop.external_apps.switch",
        "operation.definition.config.google.folder.organize.description",
        "operation.definition.config.google.folder.organize.name",
        "operation.definition.config.google.probe.description",
        "operation.definition.modelo.filing_record.import.description",
        "operation.definition.modelo.observation.local.description",
        "operation.definition.modelo.work.file.description",
        "tui.installation.result.archive_inspect.summary",
        "tui.installation.result.logs.where",
        "tui.installation.result.report.version",
        "tui.installation.result.verify.refused.content",
        "tui.installation.result.verify.refused.not_cadrumo",
        "tui.installation.result.verify.valid_unpinned",
        "tui.installation.result.verify.verified",
        "tui.installation.result.verify.verified_with_later_changes",
        "mcp.cli.error.cohort_mismatch",
        "mcp.cli.error.sdk_missing",
        "mcp.notice.aeat_access_setup_remedy",
        "mcp.notice.keychain_remedy",
        "mcp.notice.person_act_remedy",
        "mcp.notice.privilege_expansion_remedy",
        "mcp.notice.profile_changed_remedy",
        "mcp.notice.sign_in_remedy",
        "mcp.tool.status.description",
        "mcp.tool.views.description",
        "adapters.outbound.storage.google_drive.errors.create_vault_folder_no_id",
        "adapters.outbound.storage.google_drive.errors.former_vault_folder",
        "adapters.outbound.storage.google_drive.errors.vault_folder_name_blank",
        "aggregation.modelo_232_related_party.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.errors.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.certificate_not_in_custody",
        "aggregation.prevision_social_contribution.served.design_not_bundled",
        "aggregation.prevision_social_contribution.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.indirect_match",
        "aggregation.prevision_social_contribution.served.not_certified",
        "aggregation.prevision_social_contribution.served.unplaced_clave",
        "aggregation.retencion_soportada.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada.served.certificate_not_in_custody",
        "aggregation.retencion_soportada.served.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.served.ejercicio_unsupported",
        "application.invoices.figures_preview.finding.line_rate_coverage_gap",
        "application.invoices.figures_preview.finding.rate_date_projected",
        "application.iva_wallet.decision_reason.first_period_zero_activity_start_uncontrasted",
        "application.ledger.staged_check.served.fix.derive_and_figures",
        "application.modelo.calc_diagnostic.advisory_binding_value.what",
        "application.modelo.calc_diagnostic.advisory_binding_value.what_to_do",
        "application.modelo.calc_diagnostic.calculation_screen_outdated.what",
        "application.modelo.calc_diagnostic.credit_source_disagreement.what",
        "application.modelo.calc_diagnostic.deferred_binding_source.what",
        "application.modelo.calc_diagnostic.dt12_regime_window_unverified.what_to_do",
        "application.modelo.calc_diagnostic.duplicate_binding_owner.what",
        "application.modelo.calc_diagnostic.duplicate_bound_casilla_owner.what",
        "application.modelo.calc_diagnostic.duplicate_relation_owner.what",
        "application.modelo.calc_diagnostic.inferred_retencion_rate_unmatched.what",
        "application.modelo.calc_diagnostic.inferred_retencion_sectoral_rate_unconfirmed.what",
        "application.modelo.calc_diagnostic.iva_deduction_withheld_without_document.what_to_do",
        "application.modelo.calc_diagnostic.m349_clave_inferred_from_category.what",
        "application.modelo.calc_diagnostic.operator_override_diverges_from_computed.what",
        "application.modelo.calc_diagnostic.oss_no_live_source.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence_advisory.what",
        "application.modelo.calc_diagnostic.prorrata_especial_check_unavailable.what",
        "application.modelo.calc_diagnostic.settlement_not_computed.what",
        "application.modelo.calc_diagnostic.storage_degraded.what",
        "application.modelo.calc_diagnostic.terminal_origin_mismatch.what",
        "application.modelo.calc_diagnostic.unhandled_binding_source.what",
        "application.modelo.calc_diagnostic.unresolved_binding.what",
        "application.modelo.calc_diagnostic.unresolved_derived_binding.what",
        "application.modelo.calc_diagnostic.unresolved_retencion_substrate.what",
        "application.modelo.calculation_report.local_calculation_notice",
        "application.modelo.calculation_summary.filing_recorded",
        "application.modelo.calculation_summary.footer_notice",
        "application.modelo.calculation_summary.signature_meaning",
        "application.modelo.errors.export_settlement_unsupported",
        "application.modelo.errors.external_import_source_incomplete",
        "application.modelo.errors.external_import_source_revision_mismatch",
        "application.modelo.errors.external_import_unknown_casillas",
        "application.modelo.export_archive_summary.files_filing",
        "application.modelo.findings.invoice_fingerprint_absent",
        "application.modelo.findings.invoice_fingerprint_unavailable",
        "application.modelo.findings.iva_import_document_unrecordable",
        "application.modelo.findings.iva_rectification_document_unrecordable",
        "application.modelo.findings.ledger_snapshot_membership_unavailable",
        "application.modelo.lifecycle.file_confirm_message",
        "application.modelo.work_form.finding_action.file_another_way",
        "application.modelo.work_form.finding_action.shared_box_awaits_review",
        "application.operations.error_detail.record_fault",
        "application.storage.calc_sheets.engine.guide.pull_command",
        "application.storage.calc_sheets.review.labels.external_notes_notice",
        "cli.app.live.borrador.snapshot_schema_outdated.one",
        "cli.app.live.borrador.snapshot_schema_outdated.other",
        "cli.app.modelo.export.development_file_not_accepted",
        "cli.app.modelo.filing_record.import_help",
        "cli.app.modelo.work.amend_help",
        "cli.app.modelo.work.compare_taxation_help",
        "cli.app.modelo.work.report.development_software_identity",
        "cli.config.errors.profile_session_logout_unproven",
        "cli.config.errors.profile_session_outdated",
        "cli.config.google.folder.organize_help",
        "cli.config.login.notices.session_not_persisted_logon",
        "cli.ledger.add.system_state_not_assignable",
        "cli.ledger.classify.system_state_not_assignable",
        "cli.ledger.counterparty.notices.evidence_contradicts_confirmation",
        "cli.operator_surface.help.root.paragraph_local_first",
        "common.manager.open_application",
        "common.manager.startup_closing_message",
        "common.manager.startup_closing_title",
        "common.manager.startup_failed_details",
        "common.manager.startup_failed_title",
        "common.manager.startup_other_session_message",
        "common.manager.startup_other_session_title",
        "desktop.about.open",
        "desktop.about.title",
        "desktop.about.version_row",
        "desktop.account.sign_out_hint",
        "desktop.aeat_sync.borrador_guide.lead",
        "cli.app.live.sync.app_help",
        "desktop.aeat_sync.confirm",
        "desktop.aeat_sync.results.notifications.document.capture_unknown",
        "desktop.aeat_sync.results.notifications.document.not_captured",
        "desktop.aeat_sync.results.notifications.document.unparsed",
        "desktop.google.failure.needs_sign_in",
        "desktop.google.failure.not_in_this_build",
        "desktop.profile.aeat.access.refused",
        "desktop.profile.aeat.access.unknown",
        "desktop.profile.aeat.apoderado.clear_lead",
        "desktop.profile.aeat.certificates.password_remove_lead",
        "desktop.profile.aeat.certificates.remove_lead",
        "desktop.profile.aeat.diagnostics.lead",
        "desktop.profile.aeat.session.no_session",
        "desktop.profile.aeat.session.reset_lead",
        "desktop.agent.approval_review_title",
        "desktop.agent.delete_incomplete",
        "desktop.agent.service_absent",
        "desktop.agent.service_incompatible",
        "desktop.agent.service_runtime_unavailable",
        "desktop.browser.acquiring",
        "desktop.browser.dialog.answer_failed",
        "desktop.browser.ended.refused",
        "desktop.browser.ended.session_lost",
        "desktop.browser.ended.unavailable",
        "desktop.browser.failure.file_unavailable",
        "desktop.browser.failure.invalid",
        "desktop.browser.failure.refused",
        "desktop.browser.failure.unknown",
        "desktop.browser.notice.identity_mismatch",
        "desktop.browser.publication.identity_mismatch",
        "desktop.browser.publication.kept_newer",
        "desktop.browser.publication.published",
        "desktop.browser.publication.unknown",
        "desktop.browser.publication.verification_failed",
        "desktop.calendar.coverage.applicable_window_missing",
        "desktop.calendar.coverage.registry_unmodeled",
        "desktop.declarations.read_failed",
        "desktop.docs.frame_title",
        "desktop.ledger.edit.lock.derived",
        "desktop.ledger.inspector.by.derived",
        "desktop.ledger.inspector.derive.staged",
        "desktop.ledger.inspector.model.derived",
        "desktop.ledger.stock.purchase.proofs_hint",
        "desktop.ledger.stock.purchase.totals_note",
        "desktop.ledger.withholding.document_hint",
        "desktop.ledger.withholding.file_hint",
        "desktop.logs.state_missing_detail",
        "desktop.modelo.credits.dependents_unknown",
        "desktop.navigation.refused.link",
        "desktop.navigation.refused.unknown_view",
        "desktop.profile.censo.confirm",
        "desktop.providers.local_model_remove_failed",
        "desktop.providers.refused_runtime_unavailable",
        "desktop.providers.refused_timed_out",
        "desktop.providers.sign_in_agent_stopping",
        "desktop.providers.sign_in_cancel_failed",
        "desktop.providers.sign_in_cleanup_failed",
        "desktop.providers.sign_in_host_disconnected",
        "desktop.providers.sign_in_open_failed",
        "desktop.providers.sign_in_profile_required",
        "desktop.providers.sign_in_unavailable",
        "desktop.providers.sign_in_unsupported_browser",
        "desktop.providers.sign_in_unsupported_device",
        "desktop.setup.blocked.not_in_this_build",
        "desktop.setup.failure.engine_package_damaged",
        "desktop.setup.failure.no_permission",
        "desktop.setup.failure.not_in_this_build",
        "desktop.setup.refused_browser_not_removed",
        "desktop.setup.refused_local_ai_not_removed",
        "desktop.setup.refused_model_selection_unusable",
        "desktop.setup.refused_unavailable",
        "desktop.setup.stale.program_too_old",
        "desktop.setup.state.unknown",
        "desktop.setup.title",
        "desktop.settings.archive_file_filter",
        "desktop.settings.font_default",
        "desktop.settings.language",
        "desktop.settings.language_help",
        "profile.schema.field.auth.numero_soporte.format",
        "desktop.signin.refused.installation_unavailable",
        "desktop.signin.refused.keyring_unavailable",
        "desktop.signin.refused.login_session_inactive",
        "desktop.signin.refused.login_session_none",
        "desktop.signin.refused.login_session_outside",
        "desktop.signin.refused.login_session_restarted",
        "desktop.signin.refused.login_session_several",
        "desktop.signin.refused.login_session_unreadable",
        "desktop.signin.refused.manager",
        "desktop.signin.refused.runtime_unavailable",
        "desktop.signin.title",
        "desktop.startup.failed",
        "desktop.startup.starting",
        "desktop.toast.previous_close_interrupted",
        "desktop.toast.window_failed",
        "docs.legal.index.intro",
        "docs.legal.page.intro",
        "docs.site.footer.note",
        "docs.site.link.get_cadrumo",
        "errors.auth.auth_former_product_session_state",
        "errors.internal.cli_outbound_payload_boundary",
        "errors.refused.profile_access_clock_untrusted",
        "errors.refused.profile_access_door_switched_off",
        "errors.refused.profile_access_door_unavailable",
        "errors.refused.refused_application_live_nif_iva_certificate_required",
        "errors.refused.refused_cli_operation_contract_stale",
        "errors.refused.refused_llm_contention",
        "errors.refused.refused_modelo_result_disposition_uncodified",
        "errors.refused.refused_unread_setting",
        "ledger.actividad_asset.errors.charging_infrastructure_period_not_enrolled",
        "ledger.actividad_asset.errors.electric_vehicle_period_not_enrolled",
        "ledger.actividad_asset.errors.method_not_enrolled_for_kind",
        "ledger.actividad_asset.errors.method_without_resolver",
        "ledger.actividad_asset.errors.method_without_schedule_arithmetic",
        "ledger.actividad_asset.errors.modality_not_direct_estimation",
        "ledger.actividad_asset.errors.multi_shift_not_enrolled",
        "ledger.actividad_asset.errors.parameter_not_declared",
        "ledger.actividad_asset.errors.renewable_entry_year_not_enrolled",
        "ledger.actividad_asset.errors.spousal_community_ownership_unsupported",
        "ledger.actividad_asset.errors.table_class_not_enrolled",
        "ledger.actividad_asset.errors.table_class_without_group_classification",
        "ledger.actividad_asset.errors.used_original_price_not_enrolled",
        "ledger.actividad_asset.plan_absence.edition_unavailable",
        "operation.modal.refusal.unsupported_cancellation_version",
        "operation.modal.refusal.unsupported_response_control_version",
        "tui.modelo.export.result.completeness.unverified",
        "tui.modelo.export.result.warning.completeness_unverified",
        "tui.reference.intro",
        "tui.reference.summary.auth_providers",
        "tui.reference.summary.modelos",
        "tui.reference.summary.portals",
        "tui.reference.summary.support_matrix",
        "tui.root.opening",
        "tui.root.system.quit_help",
        "tui.root.title",
        "tui.search.destination_help.operations",
        "wizard.setup.family.family-convive-con-otro-progenitor.help",
        "workspace.declarations.list.advice.applicable_window_missing",
        "workspace.declarations.list.advice.registry_unmodeled",
        "workspace.declarations.list.maybe.help",
        "workspace.declarations.list.new.refused",
        "workspace.declarations.list.unreadable.help",
        "workspace.modelo.amend.motive_help",
        "workspace.modelo.bulk_confirm.intro",
        "workspace.modelo.calculate.operator_entries_at_risk",
        "workspace.modelo.calculate.operator_entries_unknown",
        "workspace.modelo.correction.kind",
        "workspace.modelo.correction.lead",
        "workspace.modelo.editability.calculated",
        "workspace.modelo.editor.affects.not_result",
        "workspace.modelo.editor.can_change.calculated",
        "workspace.modelo.editor.rules_incomplete",
        "workspace.modelo.export.election.settlement_unsupported",
        "workspace.modelo.export.instalment.advisory",
        "workspace.modelo.filing.completeness_unverified",
        "workspace.modelo.filing.lead",
        "workspace.modelo.filing.reconciliation.work_value",
        "workspace.modelo.filing.recorded_here",
        "workspace.modelo.grid.records_unknown",
        "workspace.modelo.header.own_calculation",
        "workspace.modelo.header.result.direction_unknown_help",
        "workspace.modelo.legend.meaning.origin.calculation_failed",
        "workspace.modelo.legend.meaning.origin.default_to_confirm",
        "workspace.modelo.legend.meaning.origin.imported",
        "workspace.modelo.not_writable.computed_by_formula",
        "workspace.modelo.outcome.refused_unread",
        "workspace.modelo.outcome.request_not_accepted",
        "workspace.modelo.rate.not_grounded",
        "workspace.modelo.review.operator_entries_at_risk",
        "workspace.modelo.review.operator_entries_unknown",
        "workspace.modelo.write_hold.unresolved",
        "live.errors.year_range_outside_support_envelope",
    },
    "hu": {
        "desktop.signin.refused.installation_damaged",
        "desktop.external_apps.act_add_unknown",
        "desktop.external_apps.act_invalid",
        "desktop.external_apps.act_refused",
        "desktop.external_apps.act_unavailable",
        "desktop.external_apps.act_unknown",
        "errors.refused.refused_door_switch",
        "operation.definition.config.google.folder.organize.description",
        "operation.definition.config.google.folder.organize.name",
        "operation.definition.config.google.probe.description",
        "tui.installation.result.archive_inspect.summary",
        "tui.installation.result.logs.where",
        "tui.installation.result.report.version",
        "tui.installation.result.verify.refused.content",
        "tui.installation.result.verify.refused.not_cadrumo",
        "tui.installation.result.verify.valid_unpinned",
        "tui.installation.result.verify.verified",
        "tui.installation.result.verify.verified_with_later_changes",
        "mcp.cli.error.cohort_mismatch",
        "mcp.cli.error.sdk_missing",
        "mcp.notice.aeat_access_setup_remedy",
        "mcp.notice.privilege_expansion_remedy",
        "mcp.tool.views.description",
        "adapters.outbound.storage.google_drive.errors.create_vault_folder_no_id",
        "adapters.outbound.storage.google_drive.errors.former_vault_folder",
        "adapters.outbound.storage.google_drive.errors.vault_folder_name_blank",
        "aggregation.modelo_232_related_party.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.errors.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.certificate_not_in_custody",
        "aggregation.prevision_social_contribution.served.design_not_bundled",
        "aggregation.prevision_social_contribution.served.ejercicio_unsupported",
        "aggregation.prevision_social_contribution.served.indirect_match",
        "aggregation.prevision_social_contribution.served.not_certified",
        "aggregation.prevision_social_contribution.served.unplaced_clave",
        "aggregation.retencion_soportada.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada.served.certificate_not_in_custody",
        "aggregation.retencion_soportada.served.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.errors.ejercicio_unsupported",
        "aggregation.retencion_soportada_absence.served.ejercicio_unsupported",
        "application.invoices.figures_preview.finding.line_rate_coverage_gap",
        "application.invoices.figures_preview.finding.rate_date_projected",
        "application.iva_wallet.decision_reason.first_period_zero_activity_start_uncontrasted",
        "application.ledger.staged_check.served.fix.derive_and_figures",
        "application.modelo.calc_diagnostic.advisory_binding_value.what",
        "application.modelo.calc_diagnostic.advisory_binding_value.what_to_do",
        "application.modelo.calc_diagnostic.calculation_screen_outdated.what",
        "application.modelo.calc_diagnostic.credit_source_disagreement.what",
        "application.modelo.calc_diagnostic.deferred_binding_source.what",
        "application.modelo.calc_diagnostic.duplicate_binding_owner.what",
        "application.modelo.calc_diagnostic.duplicate_bound_casilla_owner.what",
        "application.modelo.calc_diagnostic.duplicate_relation_owner.what",
        "application.modelo.calc_diagnostic.inferred_retencion_rate_unmatched.what",
        "application.modelo.calc_diagnostic.inferred_retencion_sectoral_rate_unconfirmed.what",
        "application.modelo.calc_diagnostic.iva_deduction_withheld_without_document.what_to_do",
        "application.modelo.calc_diagnostic.m349_clave_inferred_from_category.what",
        "application.modelo.calc_diagnostic.operator_override_diverges_from_computed.what",
        "application.modelo.calc_diagnostic.oss_no_live_source.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence.what",
        "application.modelo.calc_diagnostic.precedence_tier_divergence_advisory.what",
        "application.modelo.calc_diagnostic.prorrata_especial_check_unavailable.what",
        "application.modelo.calc_diagnostic.settlement_not_computed.what",
        "application.modelo.calc_diagnostic.storage_degraded.what",
        "application.modelo.calc_diagnostic.terminal_origin_mismatch.what",
        "application.modelo.calc_diagnostic.unhandled_binding_source.what",
        "application.modelo.calc_diagnostic.unresolved_binding.what",
        "application.modelo.calc_diagnostic.unresolved_derived_binding.what",
        "application.modelo.calc_diagnostic.unresolved_retencion_substrate.what",
        "application.modelo.calculation_report.local_calculation_notice",
        "application.modelo.calculation_summary.footer_notice",
        "application.modelo.calculation_summary.signature_meaning",
        "application.modelo.errors.export_settlement_unsupported",
        "application.modelo.export_archive_summary.files_filing",
        "application.modelo.findings.invoice_fingerprint_absent",
        "application.modelo.findings.invoice_fingerprint_unavailable",
        "application.modelo.findings.iva_import_document_unrecordable",
        "application.modelo.findings.iva_rectification_document_unrecordable",
        "application.modelo.findings.ledger_snapshot_membership_unavailable",
        "application.modelo.work_form.finding_action.file_another_way",
        "application.modelo.work_form.finding_action.shared_box_awaits_review",
        "application.operations.error_detail.record_fault",
        "application.storage.calc_sheets.engine.guide.pull_command",
        "application.storage.calc_sheets.review.labels.external_notes_notice",
        "cli.app.live.borrador.snapshot_schema_outdated.one",
        "cli.app.live.borrador.snapshot_schema_outdated.other",
        "cli.app.modelo.export.development_file_not_accepted",
        "cli.app.modelo.work.compare_taxation_help",
        "cli.app.modelo.work.report.development_software_identity",
        "cli.config.errors.profile_session_logout_unproven",
        "cli.config.errors.profile_session_outdated",
        "cli.config.google.folder.organize_help",
        "cli.ledger.add.system_state_not_assignable",
        "cli.ledger.classify.system_state_not_assignable",
        "cli.ledger.counterparty.notices.evidence_contradicts_confirmation",
        "cli.operator_surface.help.root.paragraph_local_first",
        "common.manager.open_application",
        "common.manager.startup_closing_message",
        "common.manager.startup_closing_title",
        "common.manager.startup_failed_details",
        "common.manager.startup_failed_title",
        "common.manager.startup_other_session_message",
        "common.manager.startup_other_session_title",
        "desktop.about.open",
        "desktop.about.title",
        "desktop.about.version_row",
        "desktop.account.sign_out_hint",
        "desktop.aeat_sync.borrador_guide.lead",
        "cli.app.live.sync.app_help",
        "desktop.aeat_sync.confirm",
        "desktop.aeat_sync.results.notifications.document.not_captured",
        "desktop.aeat_sync.results.notifications.document.unparsed",
        "desktop.google.failure.needs_sign_in",
        "desktop.google.failure.not_in_this_build",
        "desktop.profile.aeat.access.refused",
        "desktop.profile.aeat.access.unknown",
        "desktop.profile.aeat.apoderado.clear_lead",
        "desktop.profile.aeat.certificates.password_remove_lead",
        "desktop.profile.aeat.certificates.remove_lead",
        "desktop.profile.aeat.diagnostics.lead",
        "desktop.profile.aeat.session.no_session",
        "desktop.profile.aeat.session.reset_lead",
        "desktop.agent.approval_review_title",
        "desktop.agent.delete_incomplete",
        "desktop.agent.service_incompatible",
        "desktop.agent.service_runtime_unavailable",
        "desktop.browser.acquiring",
        "desktop.browser.dialog.answer_failed",
        "desktop.browser.ended.refused",
        "desktop.browser.ended.unavailable",
        "desktop.browser.failure.file_unavailable",
        "desktop.browser.failure.invalid",
        "desktop.browser.failure.refused",
        "desktop.browser.failure.unknown",
        "desktop.browser.notice.identity_mismatch",
        "desktop.browser.publication.identity_mismatch",
        "desktop.browser.publication.kept_newer",
        "desktop.browser.publication.published",
        "desktop.browser.publication.unknown",
        "desktop.browser.publication.verification_failed",
        "desktop.calendar.coverage.applicable_window_missing",
        "desktop.calendar.coverage.registry_unmodeled",
        "desktop.declarations.read_failed",
        "desktop.docs.frame_title",
        "desktop.ledger.edit.lock.derived",
        "desktop.ledger.inspector.by.derived",
        "desktop.ledger.inspector.derive.staged",
        "desktop.ledger.inspector.model.derived",
        "desktop.ledger.stock.purchase.proofs_hint",
        "desktop.ledger.stock.purchase.totals_note",
        "desktop.ledger.withholding.document_hint",
        "desktop.ledger.withholding.file_hint",
        "desktop.logs.state_missing_detail",
        "desktop.modelo.credits.dependents_unknown",
        "desktop.navigation.refused.link",
        "desktop.navigation.refused.unknown_view",
        "desktop.profile.censo.confirm",
        "desktop.providers.local_model_remove_failed",
        "desktop.providers.refused_timed_out",
        "desktop.providers.sign_in_agent_stopping",
        "desktop.providers.sign_in_cancel_failed",
        "desktop.providers.sign_in_host_disconnected",
        "desktop.providers.sign_in_open_failed",
        "desktop.providers.sign_in_unsupported_device",
        "desktop.setup.blocked.not_in_this_build",
        "desktop.setup.failure.no_permission",
        "desktop.setup.failure.not_in_this_build",
        "desktop.setup.refused_browser_not_removed",
        "desktop.setup.refused_local_ai_not_removed",
        "desktop.setup.refused_model_selection_unusable",
        "desktop.setup.refused_unavailable",
        "desktop.setup.state.unknown",
        "desktop.setup.title",
        "desktop.settings.archive_file_filter",
        "desktop.settings.font_default",
        "desktop.settings.language",
        "desktop.settings.language_help",
        "profile.schema.field.auth.numero_soporte.format",
        "desktop.signin.refused.installation_unavailable",
        "desktop.signin.refused.keyring_unavailable",
        "desktop.signin.refused.login_session_none",
        "desktop.signin.refused.login_session_outside",
        "desktop.signin.refused.login_session_restarted",
        "desktop.signin.refused.login_session_unreadable",
        "desktop.signin.refused.manager",
        "desktop.signin.refused.runtime_unavailable",
        "desktop.startup.failed",
        "desktop.startup.starting",
        "desktop.toast.previous_close_interrupted",
        "docs.legal.index.intro",
        "docs.legal.page.intro",
        "docs.site.footer.note",
        "errors.auth.auth_former_product_session_state",
        "errors.internal.cli_outbound_payload_boundary",
        "errors.refused.profile_access_clock_untrusted",
        "errors.refused.profile_access_door_switched_off",
        "errors.refused.refused_application_live_nif_iva_certificate_required",
        "errors.refused.refused_llm_contention",
        "errors.refused.refused_unread_setting",
        "ledger.actividad_asset.errors.charging_infrastructure_period_not_enrolled",
        "ledger.actividad_asset.errors.electric_vehicle_period_not_enrolled",
        "ledger.actividad_asset.errors.method_not_enrolled_for_kind",
        "ledger.actividad_asset.errors.method_without_resolver",
        "ledger.actividad_asset.errors.method_without_schedule_arithmetic",
        "ledger.actividad_asset.errors.modality_not_direct_estimation",
        "ledger.actividad_asset.errors.multi_shift_not_enrolled",
        "ledger.actividad_asset.errors.parameter_not_declared",
        "ledger.actividad_asset.errors.renewable_entry_year_not_enrolled",
        "ledger.actividad_asset.errors.spousal_community_ownership_unsupported",
        "ledger.actividad_asset.errors.table_class_not_enrolled",
        "ledger.actividad_asset.errors.table_class_without_group_classification",
        "ledger.actividad_asset.errors.used_original_price_not_enrolled",
        "ledger.actividad_asset.plan_absence.edition_unavailable",
        "tui.modelo.export.result.completeness.unverified",
        "tui.modelo.export.result.warning.completeness_unverified",
        "tui.reference.summary.auth_providers",
        "tui.reference.summary.modelos",
        "tui.reference.summary.portals",
        "tui.reference.summary.support_matrix",
        "tui.root.opening",
        "tui.root.system.quit_help",
        "tui.root.title",
        "tui.search.destination_help.operations",
        "wizard.setup.family.family-convive-con-otro-progenitor.help",
        "workspace.declarations.list.advice.applicable_window_missing",
        "workspace.declarations.list.advice.registry_unmodeled",
        "workspace.declarations.list.maybe.help",
        "workspace.declarations.list.new.refused",
        "workspace.declarations.list.unreadable.help",
        "workspace.modelo.amend.motive_help",
        "workspace.modelo.bulk_confirm.intro",
        "workspace.modelo.calculate.operator_entries_at_risk",
        "workspace.modelo.calculate.operator_entries_unknown",
        "workspace.modelo.correction.kind",
        "workspace.modelo.correction.lead",
        "workspace.modelo.editability.calculated",
        "workspace.modelo.editor.affects.not_result",
        "workspace.modelo.editor.can_change.calculated",
        "workspace.modelo.editor.rules_incomplete",
        "workspace.modelo.export.election.settlement_unsupported",
        "workspace.modelo.export.instalment.advisory",
        "workspace.modelo.filing.completeness_unverified",
        "workspace.modelo.filing.lead",
        "workspace.modelo.filing.recorded_here",
        "workspace.modelo.grid.records_unknown",
        "workspace.modelo.header.own_calculation",
        "workspace.modelo.header.result.direction_unknown_help",
        "workspace.modelo.legend.meaning.origin.calculation_failed",
        "workspace.modelo.legend.meaning.origin.default_to_confirm",
        "workspace.modelo.not_writable.computed_by_formula",
        "workspace.modelo.outcome.refused_unread",
        "workspace.modelo.outcome.request_not_accepted",
        "workspace.modelo.rate.not_grounded",
        "workspace.modelo.review.operator_entries_at_risk",
        "workspace.modelo.review.operator_entries_unknown",
        "workspace.modelo.write_hold.unresolved",
        "live.errors.year_range_outside_support_envelope",
    },
}


def _manager_for(tmp_path: Path, values: Mapping[str, str]) -> LocaleManager:
    """Write one real YAML catalogue per language and return its manager."""
    locales_dir = tmp_path / "locales"
    locales_dir.mkdir()
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    translation_key = "audit.message"
    (source_dir / "surface.py").write_text(
        f"from cadrumo.core.i18n.render import tr\n\ndef render() -> str:\n    return tr({translation_key!r})\n",
        encoding="utf-8",
    )
    for locale in _LOCALES:
        (locales_dir / f"{locale}.yml").write_text(values[locale], encoding="utf-8")
    return LocaleManager(src_dir=source_dir, locales_dir=locales_dir)


def test_extract_placeholders_matches_renderer_grammar() -> None:
    """Conversions are retained while escaped and prose braces remain literal."""
    value = (
        "pct=%{amount}; converted={subject!r}; formatted={ratio:.2f}; "
        'escaped={{ignored}}; positional={}; prose={not a placeholder}; json={"kind": 1}'
    )

    assert extract_placeholders(value) == frozenset({"amount", "subject", "ratio"})
    assert extract_placeholders("%{kept} {discarded} broken {") == frozenset({"kept", "discarded"})


def test_codebase_keys_exclude_test_module_literals(tmp_path: Path) -> None:
    """A ``tr()`` literal inside a test module never becomes a required key.

    Required keys are what production code can request; a fixture payload
    or assertion literal in a test file must not inject a phantom demand
    into every catalogue.
    """
    locales_dir = tmp_path / "locales"
    locales_dir.mkdir()
    source_dir = tmp_path / "source"
    tests_dir = source_dir / "tests"
    tests_dir.mkdir(parents=True)
    (source_dir / "surface.py").write_text(
        'from cadrumo.core.i18n.render import tr\n\ndef render() -> str:\n    return tr("prod.message")\n',
        encoding="utf-8",
    )
    (tests_dir / "test_surface.py").write_text(
        'from cadrumo.core.i18n.render import tr\n\ndef test_render() -> None:\n    assert tr("phantom.nested")\n',
        encoding="utf-8",
    )
    (source_dir / "test_toplevel.py").write_text(
        "PAYLOAD = 'return tr(\"phantom.toplevel\")'\n",
        encoding="utf-8",
    )

    keys = LocaleManager(src_dir=source_dir, locales_dir=locales_dir).get_codebase_keys()

    assert "prod.message" in keys
    assert "phantom.nested" not in keys
    assert "phantom.toplevel" not in keys


def test_set_refuses_a_blank_locale_value(tmp_path: Path) -> None:
    """The CLI write path never lets an empty or whitespace-only leaf in."""
    manager = _manager_for(
        tmp_path,
        {locale: "audit:\n  message: 'texto'\n" for locale in _LOCALES},
    )

    for blank in ("", "   "):
        with pytest.raises(LocaleError, match="must not be blank"):
            manager.set_locale_value("en", "audit.message", blank)


def test_audit_rejects_boolean_and_null_leaves(tmp_path: Path) -> None:
    """YAML booleans and nulls cannot pass as locale strings."""
    manager = _manager_for(
        tmp_path,
        {
            "ca": "message: null\n",
            "en": "message: true\n",
            "es": "message: text\n",
            "hu": "message: szöveg\n",
        },
    )

    result = manager.audit()

    violations = {
        (violation.locale_file, violation.key, violation.value_type)
        for file_result in result.files
        for violation in file_result.scalar_violations
    }
    assert violations == {("ca.yml", "message", "NoneType"), ("en.yml", "message", "bool")}
    assert not result.ok


def test_audit_reports_symmetric_key_drift_without_reference_locale(tmp_path: Path) -> None:
    """Every catalogue reports union keys it lacks; no file is canonical."""
    manager = _manager_for(
        tmp_path,
        {
            "ca": "common: ca\n",
            "en": "common: en\nen_only: value\n",
            "es": "common: es\nes_only: valor\n",
            "hu": "common: hu\n",
        },
    )

    result = manager.audit()
    missing = {file.locale_file: set(file.inter_locale_missing) for file in result.files}

    assert missing == {
        "ca.yml": {"en_only", "es_only"},
        "en.yml": {"es_only"},
        "es.yml": {"en_only"},
        "hu.yml": {"en_only", "es_only"},
    }


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (
            {
                "ca": "message: '%{amount} %{extra}'\n",
                "en": "message: '%{amount}'\n",
                "es": "message: '%{renamed}'\n",
                "hu": "message: nincs helyőrző\n",
            },
            {
                "ca.yml": frozenset({"amount", "extra"}),
                "en.yml": frozenset({"amount"}),
                "es.yml": frozenset({"renamed"}),
                "hu.yml": frozenset(),
            },
        ),
        (
            {
                "ca": "message: '{amount!r} {extra:.2f}'\n",
                "en": "message: '{amount}'\n",
                "es": "message: '{renamed!s}'\n",
                "hu": "message: nincs helyőrző\n",
            },
            {
                "ca.yml": frozenset({"amount", "extra"}),
                "en.yml": frozenset({"amount"}),
                "es.yml": frozenset({"renamed"}),
                "hu.yml": frozenset(),
            },
        ),
    ],
)
def test_audit_reports_missing_renamed_and_extra_placeholders(
    tmp_path: Path,
    values: dict[str, str],
    expected: dict[str, frozenset[str]],
) -> None:
    """Both supported syntaxes expose every per-locale placeholder variant."""
    result = _manager_for(tmp_path, values).audit()

    assert len(result.placeholder_mismatches) == 1
    mismatch = result.placeholder_mismatches[0]
    assert mismatch.key == "message"
    assert {variant.locale_file: variant.placeholders for variant in mismatch.variants} == expected


def test_audit_reports_root_and_nested_format_field_drift(tmp_path: Path) -> None:
    """Audit parity includes runtime roots and nested specification kwargs."""
    result = _manager_for(
        tmp_path,
        {
            "ca": "message: '{user.name} {amount:{width}.{precision}f}'\n",
            "en": "message: '{user.name} {amount:{width}.{precision}f}'\n",
            "es": "message: '{account.name} {amount:{width}f}'\n",
            "hu": "message: '{user.name} {amount:{width}.{precision}f}'\n",
        },
    ).audit()

    assert len(result.placeholder_mismatches) == 1
    mismatch = result.placeholder_mismatches[0]
    assert mismatch.key == "message"
    assert {variant.locale_file: variant.placeholders for variant in mismatch.variants} == {
        "ca.yml": frozenset({"user", "amount", "width", "precision"}),
        "en.yml": frozenset({"user", "amount", "width", "precision"}),
        "es.yml": frozenset({"account", "amount", "width"}),
        "hu.yml": frozenset({"user", "amount", "width", "precision"}),
    }


def test_audit_accepts_matching_conversions_escaped_and_literal_braces(tmp_path: Path) -> None:
    """Equivalent names pass despite conversion and harmless brace differences.

    Asserted on ``placeholder_mismatches`` rather than on ``result.ok``, because ``ok``
    also requires catalogue COMPLETENESS, and a fixture holding one authored key cannot
    be complete: the scaffold does not fabricate a value for a missing key.

    The property under test never involved completeness: it is that two
    spellings of one placeholder set are recognised as equivalent. That is what
    is asserted.
    """
    values = {
        locale: f"{locale} %{{amount}} {{subject!r}} {{{{escaped}}}} {{not a placeholder}}" for locale in _LOCALES
    }
    manager = _manager_for(tmp_path, {locale: "{}\n" for locale in _LOCALES})
    manager.scaffold()
    for locale, value in values.items():
        manager.set_locale_value(locale, "audit.message", value)

    result = manager.audit()

    assert result.placeholder_mismatches == (), result.placeholder_mismatches


def test_committed_catalogues_pass_production_audit(committed_locale_manager: LocaleManager) -> None:
    """The shipped four-language catalogue is accepted by the real validator."""
    manager = committed_locale_manager

    result = manager.audit()

    assert result.ok, result


def test_committed_catalogues_follow_contextual_product_identity_contract(
    committed_locale_manager: LocaleManager,
) -> None:
    """Tax and service resources preserve prose, identity, CLI, machine, and authority referents."""
    manager = committed_locale_manager

    assert PRODUCT_IDENTITY.prose_name == "Cadrumo"
    assert PRODUCT_IDENTITY.display_name == "CADRUMO"
    assert PRODUCT_IDENTITY.cli_executable == "aeat"
    assert PRODUCT_IDENTITY.python_package == PRODUCT_IDENTITY.distribution == "cadrumo"
    assert PRODUCT_IDENTITY.environment_prefix == "CADRUMO_"

    for locale in _LOCALES:
        # ``_flatten_leaf_values`` returns ``str | None``: a null leaf is a key that
        # exists but carries no text -- an untranslated modelo-schema label, or an
        # optional ``.help`` the source itself leaves empty. Those carry no prose, so
        # every referent contract below holds trivially for them, and the regex and
        # membership checks would raise ``TypeError`` on ``None`` rather than assert.
        # Filter them out, then prove the remainder is not a hollowed-out set: a
        # filter that swallowed everything would make the equality assertions pass
        # vacuously.
        leaves = {key: value for key, value in _committed_leaf_values(manager, locale).items() if value is not None}
        assert len(leaves) > 10_000, (
            f"{locale}: only {len(leaves)} non-null leaves survived filtering, so the product-identity "
            f"contract below would be asserted against a near-empty catalogue"
        )
        # Report a dead inventory entry as what it is. Without this, a key deleted
        # from the catalogue surfaces only as an opaque set difference alongside any
        # genuine contract breach, and the two read identically.
        stale_prose_keys = _PROSE_KEYS[locale] - leaves.keys()
        assert not stale_prose_keys, (
            f"{locale}: _PROSE_KEYS names {sorted(stale_prose_keys)}, absent from the catalogue. "
            "Remove the dead entries, or restore the keys alongside the code that renders them."
        )
        assert {key for key, value in leaves.items() if _PROSE_NAME_RE.search(value)} == _PROSE_KEYS[locale]
        assert {key for key, value in leaves.items() if _DISPLAY_NAME_RE.search(value)} == _IDENTITY_HEADING_KEYS
        assert not {key for key, value in leaves.items() if normalise_product_identity_references(value) != value}
        assert any(PRODUCT_IDENTITY.environment_prefix in value for value in leaves.values())
        assert any("cadrumo-vault/" in value for value in leaves.values())
        assert any("AEAT" in value for value in leaves.values())

    audit = manager.audit()
    assert audit.ok, audit


_EM_DASH = chr(0x2014)
# No key is exempted today. An exemption is added here, keyed by its exact
# ``(locale, dotted_key)`` pair with a stated reason, only for an em dash inside a
# verbatim official AEAT designation or legal citation -- never a blanket pattern
# or a line-number exemption.
_EM_DASH_EXEMPT_KEYS: frozenset[tuple[str, str]] = frozenset[tuple[str, str]]()


def test_committed_catalogues_carry_no_em_dash() -> None:
    """No shipped locale value may contain U+2014; a spaced hyphen reads naturally.

    A rendered page must never show an em dash. ``_EM_DASH_EXEMPT_KEYS`` is empty, and a
    genuinely-official exemption is added there by exact key, not by loosening this
    assertion.
    """
    manager = LocaleManager(src_dir=SRC_DIR, locales_dir=LOCALES_DIR)
    violations: list[str] = []
    for locale in _LOCALES:
        for key, value in _committed_leaf_values(manager, locale).items():
            if value is None or _EM_DASH not in value:
                continue
            if (locale, key) in _EM_DASH_EXEMPT_KEYS:
                continue
            violations.append(f"{locale}.yml:{key}")
    assert violations == [], "em dash (U+2014) found in locale value(s): " + ", ".join(violations)


def test_real_audit_cli_rejects_placeholder_drift(tmp_path: Path) -> None:
    """The Typer command renders manager findings and exits unsuccessfully."""
    manager = _manager_for(
        tmp_path,
        {
            "ca": "message: '%{amount}'\n",
            "en": "message: '%{amount}'\n",
            "es": "message: '%{total}'\n",
            "hu": "message: '%{amount}'\n",
        },
    )

    result = invoke_typer_app(app, ["audit"], obj=manager)

    assert result.exit_code == 1
    assert "placeholder mismatch key=message" in result.output
    assert "es.yml=['total']" in result.output
