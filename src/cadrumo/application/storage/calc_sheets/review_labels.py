"""Resolve workbook review copy through the canonical locale catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import MissingTranslationError, lookup_translation
from ....core.i18n.translatable import Translatable as tr
from ...modelo.calculation_notes import DERIVED_GATE_REASONS, GATE_REFUSED_REASONS, what_locale_key
from ...modelo.calculation_summary_presentation import (
    COLUMN_AMOUNT_LOCALE_KEY,
    COLUMN_FACT_VALUE_LOCALE_KEY,
    COLUMN_ORIGIN_LOCALE_KEY,
    COLUMN_SECTION_LOCALE_KEY,
)
from ...modelo.credit_resolution import CREDIT_RESOLUTION_APPLIED_REASON

_NOTE_LABEL_PREFIX: Final = "note_"
"""Label keys ``note_<reason>`` word a note that withholds a saved box, by the note catalogue's own sentence."""

REVIEW_LABEL_KEYS: Final[dict[str, tr]] = {
    "overview": tr("application.storage.calc_sheets.review.labels.overview"),
    "baseline_notice": tr("application.storage.calc_sheets.review.labels.baseline_notice"),
    "index_only_notice": tr("application.storage.calc_sheets.review.labels.index_only_notice"),
    "external_notes_notice": tr("application.storage.calc_sheets.review.labels.external_notes_notice"),
    "ledger_scope_notice": tr("application.storage.calc_sheets.review.labels.ledger_scope_notice"),
    "attribution_notice": tr("application.storage.calc_sheets.review.labels.attribution_notice"),
    "unattributed": tr("application.storage.calc_sheets.review.labels.unattributed"),
    "not_captured": tr("application.storage.calc_sheets.review.labels.not_captured"),
    "not_captured_notice": tr("application.storage.calc_sheets.review.labels.not_captured_notice"),
    "no_captured_rows": tr("application.storage.calc_sheets.review.labels.no_captured_rows"),
    "not_ledger_source": tr("application.storage.calc_sheets.review.labels.not_ledger_source"),
    "calculation_state": tr("application.storage.calc_sheets.review.labels.calculation_state"),
    "current_calculation": tr("application.storage.calc_sheets.review.labels.current_calculation"),
    "current_filing": tr("application.storage.calc_sheets.review.labels.current_filing"),
    "filing_status": tr("application.storage.calc_sheets.review.labels.filing_status"),
    "filing_status_vigente": tr("application.storage.calc_sheets.review.labels.filing_status_vigente"),
    "filing_status_supersedido": tr("application.storage.calc_sheets.review.labels.filing_status_supersedido"),
    "aeat_confirmation": tr("application.storage.calc_sheets.review.labels.aeat_confirmation"),
    "yes": tr("application.storage.calc_sheets.review.labels.yes"),
    "no": tr("application.storage.calc_sheets.review.labels.no"),
    "calculation_state_borrador": tr("application.storage.calc_sheets.review.labels.calculation_state_borrador"),
    "calculation_state_verificado_completo": tr(
        "application.storage.calc_sheets.review.labels.calculation_state_verificado_completo"
    ),
    "calculation_state_presentado": tr("application.storage.calc_sheets.review.labels.calculation_state_presentado"),
    "calculation_state_presentado_supersedido": tr(
        "application.storage.calc_sheets.review.labels.calculation_state_presentado_supersedido"
    ),
    "calculation_state_descartado": tr("application.storage.calc_sheets.review.labels.calculation_state_descartado"),
    "aeat_confirmation_pendiente": tr("application.storage.calc_sheets.review.labels.aeat_confirmation_pendiente"),
    "aeat_confirmation_confirmada": tr("application.storage.calc_sheets.review.labels.aeat_confirmation_confirmada"),
    "aeat_confirmation_discrepante": tr("application.storage.calc_sheets.review.labels.aeat_confirmation_discrepante"),
    "aeat_confirmation_descartada": tr("application.storage.calc_sheets.review.labels.aeat_confirmation_descartada"),
    "review_quality": tr("application.storage.calc_sheets.review.labels.review_quality"),
    "status_provisional": tr("application.storage.calc_sheets.review.labels.status_provisional"),
    "status_verified": tr("application.storage.calc_sheets.review.labels.status_verified"),
    "status_incomplete": tr("application.storage.calc_sheets.review.labels.status_incomplete"),
    "exported_at": tr("application.storage.calc_sheets.review.labels.exported_at"),
    "evidence_scope": tr("application.storage.calc_sheets.review.labels.evidence_scope"),
    "missing_data": tr("application.storage.calc_sheets.review.labels.missing_data"),
    "modelo": tr("application.storage.calc_sheets.review.labels.modelo"),
    "period": tr("application.storage.calc_sheets.review.labels.period"),
    "scope": tr("application.storage.calc_sheets.review.labels.scope"),
    "finding": tr("application.storage.calc_sheets.review.labels.finding"),
    "ledger": tr("application.storage.calc_sheets.review.labels.ledger"),
    "sources": tr("application.storage.calc_sheets.review.labels.sources"),
    "evidence": tr("application.storage.calc_sheets.review.labels.evidence"),
    "review": tr("application.storage.calc_sheets.review.labels.review"),
    "results": tr("application.storage.calc_sheets.review.labels.results"),
    "field": tr("application.storage.calc_sheets.review.labels.field"),
    # The calculation table's headings are the calculation report's, so both say the same.
    "value": tr(COLUMN_FACT_VALUE_LOCALE_KEY),
    "section": tr(COLUMN_SECTION_LOCALE_KEY),
    "result_amount": tr(COLUMN_AMOUNT_LOCALE_KEY),
    "source_kind": tr(COLUMN_ORIGIN_LOCALE_KEY),
    "unnumbered": tr("application.modelo.finding_fact.box_unnumbered"),
    "result_count": tr("application.storage.calc_sheets.review.labels.result_count"),
    "ledger_row_count": tr("application.storage.calc_sheets.review.labels.ledger_row_count"),
    "contribution_count": tr("application.storage.calc_sheets.review.labels.contribution_count"),
    "evidence_count": tr("application.storage.calc_sheets.review.labels.evidence_count"),
    "finding_count": tr("application.storage.calc_sheets.review.labels.finding_count"),
    "casilla": tr("application.storage.calc_sheets.review.labels.casilla"),
    "currency": tr("application.storage.calc_sheets.review.labels.currency"),
    "booked_date": tr("application.storage.calc_sheets.review.labels.booked_date"),
    "value_date": tr("application.storage.calc_sheets.review.labels.value_date"),
    "direction": tr("application.storage.calc_sheets.review.labels.direction"),
    "amount": tr("application.storage.calc_sheets.review.labels.amount"),
    "eur_value": tr("application.storage.calc_sheets.review.labels.eur_value"),
    "classification": tr("application.storage.calc_sheets.review.labels.classification"),
    "taxable_base": tr("application.storage.calc_sheets.review.labels.taxable_base"),
    "iva_amount": tr("application.storage.calc_sheets.review.labels.iva_amount"),
    "counterparty": tr("application.storage.calc_sheets.review.labels.counterparty"),
    "fx_rate": tr("application.storage.calc_sheets.review.labels.fx_rate"),
    "business_pct": tr("application.storage.calc_sheets.review.labels.business_pct"),
    "iva_rate": tr("application.storage.calc_sheets.review.labels.iva_rate"),
    "recargo_amount": tr("application.storage.calc_sheets.review.labels.recargo_amount"),
    "iva_category": tr("application.storage.calc_sheets.review.labels.iva_category"),
    "irpf_category": tr("application.storage.calc_sheets.review.labels.irpf_category"),
    "lifecycle_state": tr("application.storage.calc_sheets.review.labels.lifecycle_state"),
    "description": tr("application.storage.calc_sheets.review.labels.description"),
    "deduction_fact_kind": tr("application.storage.calc_sheets.review.labels.deduction_fact_kind"),
    "counterparty_country": tr("application.storage.calc_sheets.review.labels.counterparty_country"),
    "source_kind_ledger_row": tr("application.storage.calc_sheets.review.labels.source_kind_ledger_row"),
    "source_kind_invoice": tr("application.storage.calc_sheets.review.labels.source_kind_invoice"),
    "source_kind_manual_input": tr("application.storage.calc_sheets.review.labels.source_kind_manual_input"),
    "source_kind_adjustment": tr("application.storage.calc_sheets.review.labels.source_kind_adjustment"),
    "source_kind_unavailable": tr("application.storage.calc_sheets.review.labels.source_kind_unavailable"),
    "media_type": tr("application.storage.calc_sheets.review.labels.media_type"),
    "calculation_note": tr("application.storage.calc_sheets.review.labels.calculation_note"),
    "availability": tr("application.storage.calc_sheets.review.labels.availability"),
    "evidence_included": tr("application.storage.calc_sheets.review.labels.evidence_included"),
    "evidence_excluded": tr("application.storage.calc_sheets.review.labels.evidence_excluded"),
    "evidence_missing": tr("application.storage.calc_sheets.review.labels.evidence_missing"),
    "evidence_unavailable": tr("application.storage.calc_sheets.review.labels.evidence_unavailable"),
    "reference": tr("application.storage.calc_sheets.review.labels.reference"),
    "scenario": tr("application.storage.calc_sheets.review.labels.scenario"),
    "reviewer": tr("application.storage.calc_sheets.review.labels.reviewer"),
    "review_date": tr("application.storage.calc_sheets.review.labels.review_date"),
    "review_status": tr("application.storage.calc_sheets.review.labels.review_status"),
    "overview_hint": tr("application.storage.calc_sheets.review.labels.overview_hint"),
    "concept": tr("application.storage.calc_sheets.review.labels.concept"),
    "row": tr("application.storage.calc_sheets.review.labels.row"),
    "category": tr("application.storage.calc_sheets.review.labels.category"),
    "documents": tr("application.storage.calc_sheets.review.labels.documents"),
    "movement": tr("application.storage.calc_sheets.review.labels.movement"),
    "document": tr("application.storage.calc_sheets.review.labels.document"),
    "linked_invoice": tr("application.storage.calc_sheets.review.labels.linked_invoice"),
    "linked_invoice_unnamed": tr("application.storage.calc_sheets.review.labels.linked_invoice_unnamed"),
    "size_kb": tr("application.storage.calc_sheets.review.labels.size_kb"),
    "movements_notice": tr("application.storage.calc_sheets.review.labels.movements_notice"),
    "finding_other": tr("application.storage.calc_sheets.review.labels.finding_other"),
    "finding_original_authority_generation_unavailable": tr(
        "application.storage.calc_sheets.review.labels.finding_original_authority_generation_unavailable"
    ),
    "finding_saved_display_semantics_unavailable": tr(
        "application.storage.calc_sheets.review.labels.finding_saved_display_semantics_unavailable"
    ),
    "finding_saved_form_layout_unavailable": tr(
        "application.storage.calc_sheets.review.labels.finding_saved_form_layout_unavailable"
    ),
    "finding_captured_ledger_unavailable": tr(
        "application.storage.calc_sheets.review.labels.finding_captured_ledger_unavailable"
    ),
    "finding_amount_attribution_unavailable": tr(
        "application.storage.calc_sheets.review.labels.finding_amount_attribution_unavailable"
    ),
}


_VALUE_WORD_PREFIX: Final = "value:"
"""Label keys ``value:<family>:<token>`` say one stored token by the word the ledger grid shows for it."""

REVIEW_VALUE_WORD_FAMILIES: Final[dict[str, str]] = {
    "direction": "desktop.ledger.direction.",
    "classification": "desktop.ledger.classification.",
    "lifecycle": "desktop.ledger.lifecycle.",
    "category": "desktop.ledger.category.",
    "irpf_category": "desktop.ledger.irpf_category.",
    "iva_category": "desktop.ledger.iva_category.",
    "deduction_fact_kind": "application.ledger.entry_options.deduction_fact_kind.",
}
"""Each enrolled family of stored tokens and the catalogue prefix of its words."""


def review_value_word_key(family: str, token: str) -> str:
    """The label key that says ``token`` of an enrolled ``family`` in words."""
    if family not in REVIEW_VALUE_WORD_FAMILIES:
        raise KeyError(family)
    return f"{_VALUE_WORD_PREFIX}{family}:{token}"


def _value_word(key: str, locale: str) -> str:
    """The grid's word for a stored token, or the token itself where the catalogue has no word for it.

    A token without a word stays visible rather than blank or guessed.
    """
    family, _, token = key.removeprefix(_VALUE_WORD_PREFIX).partition(":")
    prefix = REVIEW_VALUE_WORD_FAMILIES[family]
    return lookup_translation(prefix + token.lower(), locale=locale) or token


_REVIEW_NOTE_REASONS: Final[frozenset[str]] = (
    GATE_REFUSED_REASONS | DERIVED_GATE_REASONS | frozenset({CREDIT_RESOLUTION_APPLIED_REASON})
)
"""The notes a review lists: those withholding filing, those derived from a stale screen, and an accepted one."""


def _note_translation_key(reason: str) -> str:
    if reason not in _REVIEW_NOTE_REASONS:
        raise KeyError(_NOTE_LABEL_PREFIX + reason)
    return what_locale_key(reason)


@dataclass(frozen=True, slots=True)
class ReviewWorkbookLabels:
    """Bind a review to one language and refuse untranslated required copy.

    Keys are statically enrolled for every supported locale. No fixture wording,
    key humanisation or Spanish fallback can hide an unfinished catalogue.
    """

    locale: OutputLanguage

    def __call__(self, key: str) -> str:
        """Resolve one semantic renderer label through the owning catalogue.

        A ``note_<reason>`` label is the calculation-note catalogue's sentence
        for a reason that withholds filing, so the review words it as the form does.
        A ``value:<family>:<token>`` label is the ledger grid's word for a stored token.
        """
        if key.startswith(_VALUE_WORD_PREFIX):
            return _value_word(key, self.locale.value)
        translation_key = (
            _note_translation_key(key.removeprefix(_NOTE_LABEL_PREFIX))
            if key.startswith(_NOTE_LABEL_PREFIX)
            else REVIEW_LABEL_KEYS[key]
        )
        value = lookup_translation(translation_key, locale=self.locale.value)
        if value is None or not value.strip():
            raise MissingTranslationError(key=translation_key, locale=self.locale.value)
        return value
