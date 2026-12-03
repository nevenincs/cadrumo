"""Localized labels for saved reconciliation workbook reviews."""

from __future__ import annotations

from dataclasses import dataclass

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import MissingTranslationError, lookup_translation
from ...core.i18n.translatable import Translatable as tr

_FIELD_PREFIX = "field:"
_FIELD_WORDS_PREFIX = "workspace.modelo.filing.reconciliation.field."

_LABELS = {
    "verdict_matches": tr("application.reconciliation_export.verdict_matches"),
    "verdict_mismatches": tr("application.reconciliation_export.verdict_mismatches"),
    "evidence_kind_justificante": tr("application.reconciliation_export.evidence_kind_justificante"),
    "evidence_kind_declaration": tr("application.reconciliation_export.evidence_kind_declaration"),
    "difference_kind_header_field": tr("application.reconciliation_export.difference_kind_header_field"),
    "difference_kind_total": tr("application.reconciliation_export.difference_kind_total"),
    "difference_kind_casilla": tr("application.reconciliation_export.difference_kind_casilla"),
    "title": tr("application.reconciliation_export.title"),
    "comparison_notice": tr("application.reconciliation_export.comparison_notice"),
    "record": tr("application.reconciliation_export.record"),
    "date": tr("application.reconciliation_export.date"),
    "verdict": tr("application.reconciliation_export.verdict"),
    "modelo": tr("application.reconciliation_export.modelo"),
    "year": tr("application.reconciliation_export.year"),
    "period": tr("application.reconciliation_export.period"),
    "evidence_kind": tr("application.reconciliation_export.evidence_kind"),
    "difference_count": tr("application.reconciliation_export.difference_count"),
    "advisory_count": tr("application.reconciliation_export.advisory_count"),
    "difference_kind": tr("application.reconciliation_export.difference_kind"),
    "field": tr("application.reconciliation_export.field"),
    "saved_value": tr("application.reconciliation_export.saved_value"),
    "evidence_value": tr("application.reconciliation_export.evidence_value"),
    "difference_reason": tr("application.reconciliation_export.difference_reason"),
    "advisory": tr("application.reconciliation_export.advisory"),
    "evidence_document": tr("application.reconciliation_export.evidence_document"),
    "casilla": tr("application.reconciliation_export.casilla"),
    "reason_other": tr("application.reconciliation_export.reason_other"),
    "reason_modelo_mismatch": tr("application.reconciliation_export.reason_modelo_mismatch"),
    "reason_ejercicio_mismatch": tr("application.reconciliation_export.reason_ejercicio_mismatch"),
    "reason_period_mismatch": tr("application.reconciliation_export.reason_period_mismatch"),
    "reason_tax_id_mismatch": tr("application.reconciliation_export.reason_tax_id_mismatch"),
    "reason_total_ingresar_mismatch": tr("application.reconciliation_export.reason_total_ingresar_mismatch"),
    "reason_total_devolver_mismatch": tr("application.reconciliation_export.reason_total_devolver_mismatch"),
    "reason_casilla_value_mismatch": tr("application.reconciliation_export.reason_casilla_value_mismatch"),
    "reason_casilla_missing_in_filed": tr("application.reconciliation_export.reason_casilla_missing_in_filed"),
    "reason_casilla_extra_in_filed": tr("application.reconciliation_export.reason_casilla_extra_in_filed"),
    "advisory_other": tr("application.reconciliation_export.advisory_other"),
    "advisory_extraction_profile_provisional": tr(
        "application.reconciliation_export.advisory_extraction_profile_provisional"
    ),
    "advisory_filed_figures_not_in_force": tr("application.reconciliation_export.advisory_filed_figures_not_in_force"),
    "advisory_identity_anchor_unverified": tr("application.reconciliation_export.advisory_identity_anchor_unverified"),
    "advisory_totals_not_reconciled": tr("application.reconciliation_export.advisory_totals_not_reconciled"),
}


@dataclass(frozen=True, slots=True)
class ReconciliationWorkbookLabels:
    """Resolve required workbook copy without key echo or locale fallback."""

    locale: OutputLanguage

    def __call__(self, key: str) -> str:
        """Return one localized label.

        A ``field:<name>`` label is a receipt field's printed name as the
        declaration's comparison view shows it, or the name itself where the
        catalogue has none.
        """
        if key.startswith(_FIELD_PREFIX):
            name = key.removeprefix(_FIELD_PREFIX)
            return lookup_translation(_FIELD_WORDS_PREFIX + name, locale=self.locale.value) or name
        translation_key = _LABELS[key]
        value = lookup_translation(translation_key, locale=self.locale.value)
        if value is None or not value.strip():
            raise MissingTranslationError(key=translation_key, locale=self.locale.value)
        return value
