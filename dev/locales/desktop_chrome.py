"""Desktop shell chrome strings, generated from the canonical locale catalogues.

The desktop shell is a TypeScript frontend, so it cannot call ``tr()``. It
reads one generated JSON file instead, shaped ``{"<locale>": {"<key>":
"<text>"}}`` for every supported locale. The strings themselves live only in
the canonical catalogues: the shell's own chrome under ``desktop.*``, and the
Modelo and declarations wording every frontend shares under ``workspace.*``.
This module declares which keys the shell requires and projects their values.
Nothing here holds a translation.

:data:`DESKTOP_CHROME_KEYS` is the one declaration of the shell's keys. The
locale key scan reads it as a key source, because no Python call site names
these keys and a text scan would otherwise report every one of them as stale.
A key the shell builds at runtime from a template is declared in full, member
by member, in :data:`DESKTOP_CHROME_FAMILIES`. A declared key whose view is not
written yet is also listed in :data:`DESKTOP_CHROME_AWAITING_CONSUMER`.

Generation refuses rather than degrades: a key missing, blank, echoing its own
name, or carrying placeholders the shell cannot substitute in any locale stops
the build, so a release can never show a raw key. Given the shell's source,
generation also refuses a key or template the shell names that the declaration
does not carry, because the generated file would lack it.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Final

from cadrumo.application.invoices.figures_preview_contracts import INVOICE_FIGURES_PREVIEW_LABEL_PREFIX
from cadrumo.application.ledger.evidence_page_contracts import EVIDENCE_STRUCTURED_LABEL_KEYS
from cadrumo.core.atomic_write import atomic_write_text
from cadrumo.core.external_constants import UTF_8_ENCODING
from cadrumo_client.contracts.navigation import load_navigation_register

from .chrome_projection import project_catalogue_strings
from .desktop_agent_tool_keys import AGENT_TOOL_FAMILIES, AGENT_TOOL_KEYS
from .desktop_assets_keys import (
    ASSET_FAMILIES,
    ASSET_KEYS,
    ASSET_PERCENT_PLACEHOLDER_PREFIXES,
    INVENTORY_EFFECT_KEYS,
    INVENTORY_FAMILIES,
    INVENTORY_KEYS,
    INVENTORY_PERCENT_PLACEHOLDER_PREFIXES,
    INVENTORY_SERVED_LABEL_KEYS,
)
from .desktop_entry_option_keys import (
    ENTRY_OPTION_FAMILIES,
    ENTRY_OPTION_KEYS,
    ENTRY_TOKEN_WORD_FAMILIES,
    ENTRY_TOKEN_WORD_KEYS,
    WITHHOLDING_CERTIFICATE_FIGURE_KEYS,
)
from .desktop_home_keys import DESKTOP_HOME_KEYS
from .desktop_interface_keys import DESKTOP_INTERFACE_KEYS
from .desktop_ledger_catalogue_keys import DESKTOP_LEDGER_CATALOGUE_KEYS
from .desktop_ledger_document_keys import DESKTOP_LEDGER_DOCUMENT_KEYS
from .desktop_ledger_workflow_keys import DESKTOP_LEDGER_WORKFLOW_KEYS
from .desktop_modelo_choice_keys import MODELO_CHOICE_FAMILIES, MODELO_CHOICE_KEYS
from .desktop_modelo_lifecycle_keys import DESKTOP_MODELO_LIFECYCLE_KEYS
from .desktop_operations_keys import DESKTOP_OPERATIONS_FAMILIES, DESKTOP_OPERATIONS_KEYS
from .desktop_reference_keys import DESKTOP_REFERENCE_KEYS
from .desktop_withholding_keys import DESKTOP_WITHHOLDING_KEYS
from .desktop_workspace_keys import workspace_families, workspace_keys
from .errors import LocaleError
from .invoice_figures_preview_keys import FINDING_KEYS, RATE_SLOT_KEYS, RULE_FINDING_KEYS
from .paths import LOCALES_DIR

#: The shell's locales, source locale first.
DESKTOP_LOCALES: Final[tuple[str, ...]] = ("en", "es", "ca", "hu")


#: Keys the shell composes at runtime, as ``prefix -> members``: a template
#: such as ```desktop.example.kind_${kind}``` names ``desktop.example.kind_``
#: here with every member it can produce, and each resulting key is also
#: spelled out in :data:`DESKTOP_CHROME_KEYS`.
_STATIC_DESKTOP_CHROME_FAMILIES: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType[str, tuple[str, ...]](
    {
        "desktop.dock.": ("left", "right", "top", "bottom", "tab"),
        "desktop.dock.target_": ("left", "right", "top", "bottom", "tab", "before", "after"),
        "desktop.aeat_sync.area.": (
            "census.about",
            "census.name",
            "filed.about",
            "filed.name",
            "notifications.about",
            "notifications.name",
            "iva.about",
            "iva.name",
            "borrador.about",
            "borrador.name",
            "identity.about",
            "identity.name",
            "expedientes.about",
            "expedientes.name",
        ),
        "desktop.aeat_sync.attempt.": ("failed", "nothing_found", "unknown"),
        "desktop.aeat_sync.borrador_guide.snapshot.printed.": ("one", "other"),
        "desktop.aeat_sync.borrador_guide.snapshot.state.": ("active", "superseded", "discarded"),
        "desktop.aeat_sync.borrador_guide.snapshot.values.": ("one", "other"),
        "desktop.aeat_sync.part.": ("nif_iva", "tgvi", "list", "document", "history", "wallet", "whole_history"),
        "desktop.aeat_sync.progress.": (
            "title",
            "running",
            "stopping",
            "stopped",
            "paused_status",
            "done_all",
            "done_problems",
            "stop",
            "stop_hint",
            "no_stop_hint",
            "paused",
            "resume",
            "waiting",
            "not_started",
            "outcome.brought",
            "outcome.nothing_found",
            "outcome.failed",
            "outcome.unknown",
            "outcome.not_available",
            "outcome.partial",
            "reason.session_ended",
            "reason.no_access",
            "reason.unavailable",
            "reason.refused",
            "reason.other",
            "reason.sign_in_method",
            "reason.no_period",
            "try_again",
            "try_again_for",
            "check_again",
            "check_again_for",
            "warn_unknown",
            "warn_confirm",
            "warn_cancel",
            "action_failed",
            "action_unknown",
            "unavailable",
            "uncertain",
            "reload",
            "last_known",
        ),
        "desktop.aeat_sync.results.borrador.": (
            "captured",
            "captured_superseded",
            "already_active",
            "resolved_superseded",
            "resolved_discarded",
            "nothing_found",
            "failed",
            "unknown",
        ),
        "desktop.aeat_sync.results.borrador.unowned.": ("one", "other"),
        "desktop.aeat_sync.results.changed.": (
            "census.one",
            "census.other",
            "filed.one",
            "filed.other",
            "other.one",
            "other.other",
        ),
        # A row's served actions and the outcomes they settle to.
        "desktop.aeat_sync.results.filed.action.": (
            "recapture",
            "sources",
            "receipt",
            "brought",
            "nothing_found",
            "unknown",
        ),
        "desktop.aeat_sync.results.filed.differs.": ("status",),
        "desktop.aeat_sync.results.filed.group.": ("aeat_only", "differing", "local_only", "matched"),
        "desktop.aeat_sync.results.filed.record.": ("draft", "marked_filed"),
        "desktop.aeat_sync.results.new.": (
            "filed.one",
            "filed.other",
            "notifications.one",
            "notifications.other",
            "other.one",
            "other.other",
        ),
        "desktop.aeat_sync.results.notifications.group.": ("unread", "read"),
        "desktop.aeat_sync.results.reason.": (
            "session_ended",
            "no_access",
            "unavailable",
            "refused",
            "other",
            "sign_in_method",
            "no_period",
            "partly",
        ),
        "desktop.aeat_sync.results.register_count.": ("one", "other"),
        "desktop.startup.": (
            "starting",
            "progress",
            "environment_step",
            "runtime_step",
            "workspace_step",
            "environment",
            "runtime",
            "workspace",
            "failed",
            "failure",
            "interrupted",
        ),
        "desktop.profile.view.status_": ("required", "unset", "filled"),
        "desktop.attendance.": ("network", "changes", "delegation", "period_independent"),
        "desktop.calendar.coverage.": (
            "applicable_window_missing",
            "applicability_undetermined",
            "registry_unmodeled",
        ),
        "desktop.calendar.event.": ("filing", "message"),
        "desktop.calendar.state.": ("due", "filed", "late", "unknown"),
        "desktop.past_filings.match.": ("aeat_only", "differing", "local_only", "matched"),
        "desktop.ledger.section.": ("movements", "invoices", "documents", "assets", "rules", "registers", "health"),
        "desktop.ledger.classification.": (
            "business",
            "personal",
            "mixed",
            "not_yet_processed",
            "processed_unclassified",
            "skipped_by_rule",
            "failed_validation",
            "reviewed_excluded",
        ),
        "desktop.ledger.classify.as_": ("business", "personal", "mixed"),
        "desktop.ledger.classify.title_": ("business", "mixed", "personal", "category"),
        "desktop.ledger.column.": (
            "select",
            "status",
            "date",
            "description",
            "counterparty",
            "direction",
            "amount",
            "eur",
            "classification",
            "category",
            "iva_category",
            "taxable_base",
            "iva_rate",
            "iva_amount",
            "irpf_category",
            "retencion",
            "invoice",
            "documents",
            "group_label",
            "notes",
            "lifecycle",
            "classified_by",
            "modified",
            "account",
        ),
        "desktop.ledger.columns.preset.": ("review", "iva", "irpf", "everything"),
        "desktop.ledger.direction.": ("incoming", "outgoing", "internal_transfer"),
        "desktop.ledger.group.": (
            "category",
            "category_family",
            "classification",
            "status",
            "direction",
            "month",
            "group_label",
            "iva_category",
            "counterparty",
            "description",
            "account",
        ),
        "desktop.ledger.group.empty.": (
            "category",
            "category_family",
            "classification",
            "status",
            "direction",
            "month",
            "group_label",
            "iva_category",
            "counterparty",
            "description",
            "account",
        ),
        "desktop.ledger.import_issue.": ("original_file", "gap", "duplicate", "parser"),
        "desktop.ledger.lifecycle.": ("active", "archived", "stashed", "split"),
        "desktop.ledger.readiness_filter.": ("issues", "to_classify", "no_rate"),
        "desktop.ledger.reason.": (
            "missing_business_classification",
            "missing_category",
            "missing_taxable_base",
            "missing_iva_amount",
            "missing_iva_rate",
            "missing_eur_tax_substrate",
            "missing_counterparty_identification_state",
            "domestic_identification_on_intra_community_transaction",
            "eu_member_state_on_export_transaction",
            "missing_counterparty_establishment_on_export",
            "one_stop_shop_registration_unstated",
            "inadmissible_deduction_classification",
            "missing_deduction_invoice",
            "missing_deduction_import_document",
            "missing_deduction_reagp_receipt",
            "missing_deduction_rectification_document",
            "missing_deduction_classification",
            "missing_proportionality_reference",
            "unsupported_currency",
            "unsupported_period",
            "censo_ratio_mismatch",
            "missing_home_office_afectacion",
            "anomaly_non_declarable_iva_category",
            "anomaly_non_declarable_recargo_equivalencia",
            "invoice_deduction_family_unresolved",
            "invoice_category_contradicted",
            "movement_invoice_double_count",
            "linked_movement_contradicts_invoice",
            "invoice_recargo_split_unresolved",
            "invoice_recargo_not_declarable",
            "invoice_rectificativa_modification_unmodelled",
            "invoice_rectificativa_period_needs_fact",
            "invoice_rectificativa_deduction_row_undeclarable",
            "invoice_rectificativa_issued_row_undeclarable",
            "invoice_used_goods_margin_unmodelled",
            "invoice_iva_category_unresolved",
            "invoice_cash_accounting_regime_unmodelled",
        ),
        "desktop.ledger.reason_detail.": (
            "missing_business_classification",
            "missing_category",
            "missing_taxable_base",
            "missing_iva_amount",
            "missing_iva_rate",
            "missing_eur_tax_substrate",
            "missing_counterparty_identification_state",
            "domestic_identification_on_intra_community_transaction",
            "eu_member_state_on_export_transaction",
            "missing_counterparty_establishment_on_export",
            "one_stop_shop_registration_unstated",
            "inadmissible_deduction_classification",
            "missing_deduction_invoice",
            "missing_deduction_import_document",
            "missing_deduction_reagp_receipt",
            "missing_deduction_rectification_document",
            "missing_deduction_classification",
            "missing_proportionality_reference",
            "unsupported_currency",
            "unsupported_period",
            "censo_ratio_mismatch",
            "missing_home_office_afectacion",
            "anomaly_non_declarable_iva_category",
            "anomaly_non_declarable_recargo_equivalencia",
            "invoice_deduction_family_unresolved",
            "invoice_category_contradicted",
            "movement_invoice_double_count",
            "linked_movement_contradicts_invoice",
            "invoice_recargo_split_unresolved",
            "invoice_recargo_not_declarable",
            "invoice_rectificativa_modification_unmodelled",
            "invoice_rectificativa_period_needs_fact",
            "invoice_rectificativa_deduction_row_undeclarable",
            "invoice_rectificativa_issued_row_undeclarable",
            "invoice_used_goods_margin_unmodelled",
            "invoice_iva_category_unresolved",
            "invoice_cash_accounting_regime_unmodelled",
        ),
        "desktop.ledger.review.": ("pending", "reviewed", "skipped", "excluded"),
        "desktop.ledger.sort.": ("asc", "desc"),
        "desktop.ledger.sort.key.": (
            "date",
            "value_date",
            "created_at",
            "classified_at",
            "amount",
            "description",
            "counterparty",
            "classification",
            "category",
            "iva_category",
            "eur",
            "status",
            "direction",
            "group_label",
            "lifecycle",
            "modified",
            "taxable_base",
            "iva_rate",
            "iva_amount",
            "irpf_category",
            "notes",
            "classified_by",
            "select",
            "invoice",
            "documents",
            "account",
        ),
        "desktop.ledger.retencion_held_back.": (
            "received_invoice_income_kind_undeclared",
            "received_invoice_entity_professional_fee",
            "received_invoice_recipient_unknown",
            "received_invoice_non_resident",
            "received_invoice_rate_unrecognised",
            "received_invoice_rent_rate_unrecognised",
            "received_invoice_invoice_incomplete",
        ),
        "desktop.ledger.status.": ("pending", "needs_fixing", "done", "skipped", "excluded"),
        "desktop.ledger.view.": ("all", "to_classify", "to_fix", "to_match", "foreign", "business_expenses"),
        "desktop.ledger.import.refusal.": (
            "transaction_validation",
            "own_account_mismatch",
            "result_limit",
            "source_changed",
            "empty_directory",
            "file_limit",
            "reader_unavailable",
            "format_not_installed",
            "statement_account_missing",
            "columns_unrecognised",
            "invalid_rows",
        ),
        "desktop.ledger.import.diagnostic.": (
            "no_rows",
            "already_in_ledger",
            "all_already_in_ledger",
            "same_identity",
            "repeated",
            "gap",
            "verified",
            "unreadable",
        ),
        "desktop.ledger.import.role.": (
            "unmapped",
            "counterparty_nif",
            "counterparty_name",
            "invoice_number",
            "invoice_date",
            "taxable_base",
            "iva_rate",
            "iva_category",
            "operation_type",
            "invoice_class",
            "series",
            "rectifies_invoice_number",
            "rectification_method",
            "rectification_cause",
            "rectification_direction",
            "document_received_on",
            "retencion_amount",
            "retencion_rate",
            "recargo_amount",
            "currency",
            "fx_rate",
            "country_code",
            "notes",
        ),
        "desktop.ledger.import.role_source.": ("exact", "model", "operator", "unmapped"),
        "desktop.ledger.import.direction.": ("incoming", "outgoing", "internal_transfer"),
        "desktop.ledger.import.row_outcome.": ("new", "already_in_ledger", "likely_duplicate"),
        "desktop.ledger.import.filter.": ("bank", "book", "documents"),
        "desktop.ledger.import.kind.": ("bank", "book", "documents"),
        "desktop.ledger.import.drop.": ("bank", "book", "documents"),
        "desktop.ledger.import.accepts.": ("bank", "book", "documents"),
        "desktop.ledger.import.step.": ("what", "preview", "result"),
        "desktop.ledger.import.heading.": ("what", "preview", "result"),
        "desktop.ledger.import.kind_": ("received", "issued"),
        "desktop.ledger.import.account_": ("detected", "unregistered", "no_accounts"),
        "desktop.ledger.export.filter.": ("csv", "xlsx"),
        "desktop.ledger.export.format_": ("csv", "xlsx"),
        "desktop.ledger.export.tsv.": (
            "kind",
            "series",
            "number",
            "date",
            "counterparty",
            "tax_id",
            "country",
            "base",
            "iva",
            "total",
            "currency",
            "payment",
            "description",
            "direction",
            "amount",
            "classification",
            "category",
            "group",
            "id",
        ),
        "desktop.ledger.invoices.column.": (
            "number",
            "kind",
            "date",
            "operation_date",
            "counterparty",
            "tax_id",
            "country",
            "class",
            "base",
            "iva",
            "recargo",
            "retention",
            "total",
            "currency",
            "linked",
            "payment",
            "notes",
        ),
        "desktop.ledger.invoices.field.": (
            "counterparty_name",
            "counterparty_country",
            "notes",
            "payment_status",
            "iva_category",
            "operation_type",
            "operation_date",
            "retention_rate",
            "retention_amount",
            "series",
            "invoice_class",
            "rectifies_invoice_number",
            "rectification_method",
            "rectification_cause",
            "rectification_direction",
            "document_received_on",
            "payment_id",
            "fx_rate",
            "taxable_base",
        ),
        "desktop.ledger.invoices.requirement.": (
            "kind",
            "counterparty_name",
            "counterparty_country",
            "invoice_number",
            "issued_at",
            "currency",
            "iva_category",
            "lines",
            "invoice_class",
        ),
        "desktop.ledger.invoices.kind.": ("issued", "received"),
        "desktop.ledger.invoices.kind_choice.": ("issued", "received"),
        "desktop.ledger.invoices.kinds.": ("all", "issued", "received"),
        "desktop.ledger.invoices.line.": (
            "description",
            "quantity",
            "unit_price",
            "subtotal",
            "rate",
            "iva",
            "category",
        ),
        "desktop.ledger.invoices.linked_payment.": ("partial", "whole", "exceeds"),
        "desktop.ledger.invoices.linked_payment.take.": ("paid", "partially_paid"),
        "desktop.ledger.invoices.linked_payment.uncounted.": ("direction", "currency", "split"),
        "desktop.ledger.invoices.payment.": ("paid", "pending", "partially_paid", "overdue", "cancelled"),
        "desktop.ledger.invoices.source_document_hint.": ("issued", "received"),
        "desktop.ledger.invoices.documents.format.": ("pdf", "einvoice", "image", "other"),
        # The public payees the registry's categories profile names.
        "desktop.ledger.public_payee.": ("tesoreria_general_seguridad_social",),
        "desktop.ledger.inspector.linked_invoice_classification.": (
            "issued_invoice_collected",
            "received_invoice_share",
            "flow_differs",
        ),
        "desktop.ledger.invoices.problem.": (
            "choose_kind",
            "choose_rate",
            "no_line",
            "payment_id_shape",
        ),
        "desktop.ledger.invoices.refusal.": (
            "limits_unavailable",
            "too_long",
            "signed",
            "exponent",
            "currency_symbol",
            "comma_decimal",
            "grouping",
            "ambiguous_grouping",
            "too_many_decimals",
            "zero",
            "not_a_number",
            "percent_as_fraction",
            "percent_above_100",
            "date_not_iso",
            "date_not_in_calendar",
            "not_a_date",
            "line_break",
        ),
        "desktop.ledger.documents.viewer.refused.": (
            "not_found",
            "digest_mismatch",
            "unsupported_media",
            "too_large",
            "out_of_range",
            "unreadable",
        ),
        "desktop.ledger.documents.field.": (
            "supplier_name",
            "supplier_tax_id",
            "customer_name",
            "customer_tax_id",
            "counterparty_name",
            "counterparty_tax_id",
            "invoice_number",
            "series",
            "invoice_series",
            "invoice_date",
            "taxable_base",
            "iva_rate",
            "iva_amount",
            "recargo_amount",
            "retention_rate",
            "retencion_rate",
            "retention_amount",
            "retencion_amount",
            "grand_total",
            "currency",
        ),
        "desktop.ledger.documents.grounding.": (
            "reconciled",
            "anchored",
            "unanchored",
            "ambiguous",
            "contradicted",
        ),
        "desktop.ledger.documents.origin.": (
            "exact_structured",
            "text_layer",
            "text_rules",
            "vision",
            "tabular_mapped",
            "operator",
            "derived",
        ),
        "desktop.ledger.documents.hold.": (
            "choose_kind",
            "country",
            "currency",
            "findings",
            "corrections",
            "duplicate",
        ),
        "desktop.ledger.documents.media.": (
            "pdf",
            "image",
        ),
        "desktop.ledger.documents.record.": (
            "supplier",
            "invoice_number",
            "invoice_date",
            "taxable_base",
            "iva_rate",
            "iva_amount",
            "notes",
        ),
        "desktop.ledger.documents.source.": (
            "local_file",
            "gmail",
            "google_drive",
            "url",
            "inline",
        ),
        "desktop.ledger.documents.tab.": (
            "review",
            "records",
            "attachments",
            "folder",
            "sent",
            "readers",
        ),
        "desktop.ledger.documents.batch_status.": (
            "ingested",
            "no_op",
            "refused",
            "pending_review",
            "paused",
        ),
        "desktop.ledger.edit.refusal.": (
            "limits_unavailable",
            "too_long",
            "signed",
            "exponent",
            "currency_symbol",
            "comma_decimal",
            "grouping",
            "ambiguous_grouping",
            "too_many_decimals",
            "zero",
            "not_a_number",
            "percent_as_fraction",
            "percent_above_100",
            "date_not_iso",
            "date_not_in_calendar",
            "not_a_date",
            "year_not_a_number",
            "line_break",
            "not_an_iban",
            "not_a_bic",
            "not_a_country",
            "not_a_currency",
            "required",
            "cannot_clear",
            "unknown_choice",
            "needs_share",
            "locked",
        ),
        "desktop.ledger.edit.step.": (
            "set",
            "clear",
            "paste",
            "fill",
            "bulk_set",
            "revert_cell",
            "revert_movement",
            "discard",
            "add_draft",
            "edit_draft",
            "remove_draft",
            "stage_action",
            "drop_action",
        ),
        "desktop.ledger.edit.lock.": ("sealed", "transfer", "income", "after_add", "derived", "needs_direction"),
        "desktop.ledger.edit.held.": ("cannot_clear", "needs_classification"),
        "desktop.ledger.field.": (
            "booked_date",
            "value_date",
            "operation_date",
            "accrual_date",
            "currency",
            "business_pct",
            "usage_ratio_id",
            "counterparty_country",
            "counterparty_identification_state",
            "deduction_fact_kind",
            "investment_asset_id",
            "regularized_year",
            "own_account_id",
            "recargo_amount",
            "m210_income_classification",
            "art_104_tres_exclusion",
            "attachment_ids",
            "input_classification",
            "prorrata_reference",
            "prorrata_sector_id",
            "purchase_invoice_evidence_id",
            "taxable_base_eur",
            "iva_amount_eur",
            "recargo_amount_eur",
        ),
        "desktop.ledger.paste.refused_": ("unclosed_quote", "empty"),
        "desktop.ledger.paused.found_": ("saved", "not_saved", "undetermined"),
        "desktop.ledger.paused.counted_": ("saved", "not_saved", "undetermined"),
        "desktop.ledger.apply.": ("mine", "theirs"),
        "desktop.ledger.apply.gone_": ("mine", "theirs"),
        "desktop.ledger.apply.blocker.": (
            "gone",
            "not_active",
            "sealed",
            "action_and_edits",
            "exclude_and_classification",
            "suggestion_and_edits",
            "suggestion_and_rules",
            "suggestion_needs_share",
            "actions_conflict",
            "too_large",
            "sealed_unread",
        ),
        "desktop.ledger.apply.action.": (
            "link",
            "unlink",
            "detach",
            "archive",
            "stash",
            "restore",
            "exclude",
            "split",
            "merge",
            "remove",
            "suggestion",
            "m210",
            "eur_derive",
        ),
        "desktop.ledger.apply.outcome.not_sent_": (
            "paused",
            "stopped",
            "after_refusal",
            "after_part",
            "parts_unnamed",
            "unreviewed",
        ),
        "desktop.ledger.batch.count.": ("applied", "unchanged", "refused", "conflict"),
        "desktop.ledger.batch.written.": ("applied", "unchanged", "refused", "conflict"),
        "desktop.ledger.batch.cause.": ("not_active", "sealed", "invalid"),
        "desktop.ledger.properties.group.": ("classification", "iva", "irpf", "counterparty", "notes", "group"),
        "desktop.ledger.apply.tally.": (
            "applied",
            "unchanged",
            "settled",
            "refused",
            "unknown",
            "saved_unread",
            "not_sent",
        ),
        "desktop.ledger.accounts.holding.": ("titular", "cotitular"),
        "desktop.ledger.accounts.iban_problem.": ("shape",),
        "desktop.ledger.accounts.named.": ("update", "close", "designate"),
        "desktop.ledger.accounts.role.": ("charge", "refund"),
        "desktop.ledger.accounts.submit.": ("add", "update", "close", "designate"),
        "desktop.ledger.assets.field.": (
            "acquired_condition",
            "acquisition",
            "acquisition_shape",
            "allocation_provenance",
            "basis",
            "basis_stage",
            "business_use_share",
            "class",
            "coefficient",
            "description",
            "digit_order",
            "digit_period",
            "disposal_date",
            "disposal_reason",
            "document_kind",
            "document_number",
            "in_service_date",
            "kind",
            "later_affectation",
            "low_value_election",
            "low_value_evidence",
            "market_value",
            "method",
            "name",
            "non_deductible_iva",
            "non_deductible_iva_hint",
            "opening_amount",
            "opening_method",
            "opening_status",
            "opening_through",
            "prior_regime",
            "proceeds",
            "research_evidence",
            "residual_value",
            "serial",
            "supplier_name",
            "supplier_tax_id",
            "transmission_costs",
            "used_determination",
            "used_evidence",
            "used_price",
        ),
        "desktop.ledger.assets.submit.": ("create", "correct", "forecast"),
        "desktop.ledger.counterparty.scope.": (
            "es_mainland",
            "es_canarias",
            "es_ceuta_melilla",
            "eu_member",
            "third_country",
        ),
        "desktop.ledger.counterparty.source.": ("document_evidence", "profile_authority", "operator_assertion"),
        "desktop.ledger.health.count.": ("active", "archived", "stashed", "split", "pending", "reviewed", "skipped"),
        "desktop.ledger.prorrata.action.": (
            "seed",
            "declare_sector",
            "elect_general",
            "elect_especial",
            "revoke_especial",
            "seed_sector",
            "settle_sector",
            "declare_gross",
        ),
        "desktop.ledger.prorrata.form.": (
            "seed",
            "declare_sector",
            "elect_general",
            "elect_especial",
            "revoke_especial",
            "seed_sector",
            "settle_sector",
            "declare_gross",
        ),
        "desktop.ledger.prorrata.kind.": ("provisional", "definitiva"),
        "desktop.ledger.prorrata.regime.": ("general", "especial"),
        "desktop.ledger.ratios.kind.": (
            "full_deductible",
            "statutory_cap",
            "usage_ratio_home_area",
            "usage_ratio_personal",
        ),
        "desktop.ledger.registers.area.": ("accounts", "prorrata", "capital", "withholding"),
        "desktop.ledger.withholding.action.": ("record", "attest"),
        "desktop.ledger.withholding.column.": (
            "integro",
            "especie",
            "retencion",
            "ingreso",
            "repercutido",
            "pago",
        ),
        "desktop.ledger.withholding.form.": ("record", "attest"),
        "desktop.ledger.withholding.origin.": ("payer_certificate", "operator_declaration"),
        "desktop.ledger.rules.area.": ("rules", "ratios", "counterparties", "diagnostics"),
        "desktop.ledger.rules.refusal.": (
            "empty_pattern",
            "invalid_pattern",
            "pattern_too_long",
            "pattern_overrun",
            "category",
            "invalid_command",
        ),
        **ASSET_FAMILIES,
        **INVENTORY_FAMILIES,
        **ENTRY_OPTION_FAMILIES,
        **ENTRY_TOKEN_WORD_FAMILIES,
        **MODELO_CHOICE_FAMILIES,
        **DESKTOP_OPERATIONS_FAMILIES,
        **AGENT_TOOL_FAMILIES,
    }
)


def desktop_chrome_families() -> Mapping[str, tuple[str, ...]]:
    """Return all desktop chrome families, composing workspace families lazily."""
    return MappingProxyType({**_STATIC_DESKTOP_CHROME_FAMILIES, **workspace_families()})


_STATIC_DESKTOP_CHROME_KEYS: Final[frozenset[str]] = (
    DESKTOP_LEDGER_DOCUMENT_KEYS
    | DESKTOP_LEDGER_WORKFLOW_KEYS
    | DESKTOP_LEDGER_CATALOGUE_KEYS
    | DESKTOP_INTERFACE_KEYS
    | DESKTOP_HOME_KEYS
    | DESKTOP_MODELO_LIFECYCLE_KEYS
    | DESKTOP_OPERATIONS_KEYS
    | DESKTOP_REFERENCE_KEYS
    | DESKTOP_WITHHOLDING_KEYS
    | ASSET_KEYS
    | INVENTORY_KEYS
    | INVENTORY_EFFECT_KEYS
    | ENTRY_OPTION_KEYS
    | ENTRY_TOKEN_WORD_KEYS
    | MODELO_CHOICE_KEYS
    | AGENT_TOOL_KEYS
    | FINDING_KEYS
    | RULE_FINDING_KEYS
    | RATE_SLOT_KEYS
    | EVIDENCE_STRUCTURED_LABEL_KEYS
)


def desktop_chrome_keys() -> frozenset[str]:
    """Return all desktop chrome keys, composing workspace keys lazily."""
    return _STATIC_DESKTOP_CHROME_KEYS | workspace_keys()


#: Declared keys no shell source names yet, because their view is still being
#: written. They are authored and generated like every other key; the drift
#: check holds the rest of the declaration to an exact match with the shell
#: source and refuses any key here once the shell names it, so a key leaves
#: this set when its view lands and the set only shrinks.
DESKTOP_CHROME_AWAITING_CONSUMER: Final[frozenset[str]] = frozenset[str]()

#: Keys the application serves with its data and the shell translates as they
#: come, so its source never names them. Their declaration reads the same
#: shape that serves them, and generation refuses until each word is authored.
DESKTOP_CHROME_SERVED_KEYS: Final[frozenset[str]] = (
    MODELO_CHOICE_KEYS
    | FINDING_KEYS
    | RULE_FINDING_KEYS
    | RATE_SLOT_KEYS
    | EVIDENCE_STRUCTURED_LABEL_KEYS
    | INVENTORY_EFFECT_KEYS
    | INVENTORY_SERVED_LABEL_KEYS
    | WITHHOLDING_CERTIFICATE_FIGURE_KEYS
)

#: A whole key in quotes, or the fixed head of a template literal up to ``${``.
_SHELL_LITERAL_KEY: Final[re.Pattern[str]] = re.compile(
    r"""["'`]((?:desktop|workspace|google_review|ledger\.actividad_asset|tui\.ledger\.activity_asset|tui\.modelo\.export\.result\.warning|application\.modelo\.findings|application\.modelo\.lifecycle|application\.inventory\.labels|application\.inventory\.service|application\.ledger\.entry_options|application\.modelo\.edit_choice|auth\.sync\.requirement)\.[A-Za-z0-9_.]+|application\.inventory\.advisories\.)["'`]"""
)
_SHELL_TEMPLATE_HEAD: Final[re.Pattern[str]] = re.compile(
    r"`((?:desktop|workspace|google_review|ledger\.actividad_asset)\.[A-Za-z0-9_.]*)\$\{"
)


def shell_key_references(source: Path) -> tuple[frozenset[str], frozenset[str]]:
    """Return the literal keys and the template prefixes the shell source names.

    Generated files are skipped: they hold the strings, not the uses of them.

    Raises:
        LocaleError: when ``source`` holds no TypeScript, so nothing would be checked.
    """
    literals: set[str] = set()
    templates: set[str] = set()
    sources = [
        path
        for pattern in ("*.ts", "*.tsx")
        for path in source.rglob(pattern)
        if "generated" not in path.relative_to(source).parts
    ]
    if not sources:
        raise LocaleError(f"No desktop shell source under {source}, so no key it names could be checked")
    for path in sources:
        text = path.read_text(encoding=UTF_8_ENCODING)
        literals.update(_SHELL_LITERAL_KEY.findall(text))
        templates.update(_SHELL_TEMPLATE_HEAD.findall(text))
    # A constant such as ``"desktop.example.progress."`` that later code joins
    # with a member names a family, not a catalogue leaf.
    templates.update(key for key in literals if key.endswith("."))
    literals = {key for key in literals if not key.endswith(".")}
    return frozenset(literals), frozenset(templates)


def shell_named_keys(
    literals: frozenset[str], templates: frozenset[str], families: Mapping[str, tuple[str, ...]]
) -> frozenset[str]:
    """Return every key named, expanding the templates that have a declared family.

    A prefix whose served members join it without a separator, such as
    ``desktop.example.s`` before ``1``, is a literal in the source; naming a declared family
    prefix is naming the family, not a catalogue leaf.
    """
    named_prefixes = (templates | literals) & families.keys()
    return (literals - families.keys()) | frozenset(
        f"{prefix}{member}" for prefix in named_prefixes for member in families[prefix]
    )


def shell_drift(
    source: Path,
    keys: frozenset[str] | None = None,
    families: Mapping[str, tuple[str, ...]] | None = None,
) -> dict[str, list[str]]:
    """Compare what the shell source names with a key declaration."""
    selected_keys = (
        desktop_chrome_keys() - DESKTOP_CHROME_AWAITING_CONSUMER - DESKTOP_CHROME_SERVED_KEYS if keys is None else keys
    )
    selected_families = desktop_chrome_families() if families is None else families
    literals, templates = shell_key_references(source)
    used = shell_named_keys(literals, templates, selected_families)
    return {
        "undeclared_templates": sorted(templates - selected_families.keys()),
        "undeclared": sorted(used - selected_keys),
        "unused": sorted(selected_keys - used),
    }


def refuse_unbuilt_shell_keys(source: Path) -> None:
    """Refuse a key or template the shell names that generation would not carry.

    Such a key is absent from the generated file, so the shell would show the key
    itself; the build stops instead. A declared key nothing names yet is the drift
    test's concern and does not stop a build.
    """
    drift = shell_drift(source, desktop_chrome_keys(), desktop_chrome_families())
    missing = drift["undeclared_templates"] + drift["undeclared"]
    if missing:
        raise LocaleError("The desktop shell names keys the chrome declaration does not carry: " + ", ".join(missing))


#: The navigation register's label keys, read through its validating loader.
#: The shell reads them by key from its generated navigation projection, never
#: by name in its source, so they are generated beside the declared keys rather
#: than declared with them; a missing translation refuses generation the same way.
DESKTOP_NAVIGATION_LABEL_KEYS: Final[frozenset[str]] = frozenset(
    element.label for element in load_navigation_register().elements
)

#: The navigation register's search-keyword keys, read the same way. The
#: palette finds an element by its keywords in the person's language, so each
#: is generated in every locale beside its label.
DESKTOP_NAVIGATION_KEYWORD_KEYS: Final[frozenset[str]] = frozenset(
    element.keywords for element in load_navigation_register().elements
)


_PERCENT_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"%\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _in_shell_form(key: str, value: str) -> str:
    """Write the ``%{name}`` placeholders of a backend-rendered key as the ``{name}`` the shell substitutes.

    Only the families the backend renders itself are converted: it renders a
    ``%{name}`` placeholder and a ``{name}`` one the same way, so the sentence is
    unchanged. Every other key still refuses the form.
    """
    if not key.startswith(
        (
            *ASSET_PERCENT_PLACEHOLDER_PREFIXES,
            *INVENTORY_PERCENT_PLACEHOLDER_PREFIXES,
            INVOICE_FIGURES_PREVIEW_LABEL_PREFIX,
        )
    ):
        return value
    return _PERCENT_PLACEHOLDER.sub(r"{\1}", value)


def desktop_chrome_strings(
    locales_dir: Path = LOCALES_DIR,
    *,
    keys: frozenset[str] | None = None,
    locales: Sequence[str] = DESKTOP_LOCALES,
) -> dict[str, dict[str, str]]:
    """Project the declared keys out of every locale catalogue.

    Raises:
        LocaleError: when any declared key is not an authored string in every
            locale, or its placeholders differ between locales or use a form
            the shell does not substitute.
    """
    selected_keys = (
        desktop_chrome_keys() | DESKTOP_NAVIGATION_LABEL_KEYS | DESKTOP_NAVIGATION_KEYWORD_KEYS
        if keys is None
        else keys
    )
    return project_catalogue_strings(locales_dir, keys=selected_keys, locales=locales, shell_form=_in_shell_form)


def render_desktop_chrome(strings: Mapping[str, Mapping[str, str]]) -> str:
    """Serialize the projection deterministically, keys sorted, as plain UTF-8 JSON."""
    return json.dumps(strings, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Write the desktop shell's chrome strings."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # The build names where its generated inputs go; nothing is written into the source tree by default.
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--shell-source",
        type=Path,
        help="the shell's TypeScript source; refuse a key it names that generation would not carry",
    )
    arguments = parser.parse_args(argv)
    shell_source: object = arguments.shell_source
    try:
        if isinstance(shell_source, Path):
            refuse_unbuilt_shell_keys(shell_source)
        strings = desktop_chrome_strings()
    except LocaleError as exc:
        parser.exit(1, f"refused: {exc}\n")
    output: object = arguments.output
    if not isinstance(output, Path):
        parser.error("--output must resolve to a filesystem path")
    output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(output, render_desktop_chrome(strings), encoding=UTF_8_ENCODING)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
