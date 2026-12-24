"""The words that state a request field's unit or vocabulary reach the schema a reader is served."""

from __future__ import annotations

import re

import pytest
from pydantic import BaseModel

from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import lookup_translation

from ...ledger.list_operation import LedgerListRequest
from ...operations.registry_schema_validation import worded_model_json_schema
from ...operations.request_schema_wording import (
    described_request_paths,
    request_description_key,
    text_free_json_schema,
    worded_request_schema,
)
from ..catalogue_add_contracts import INVOICE_ADD_OPERATION_DEFINITION_ID, InvoiceAddRequest
from ..figures_preview_contracts import INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID, InvoiceFiguresPreviewRequest

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_LANGUAGES = tuple(language.value for language in OutputLanguage)
_LEDGER_LIST_DEFINITION_ID = "ledger.list"

_CASES = (
    (INVOICE_ADD_OPERATION_DEFINITION_ID, InvoiceAddRequest, "retention_rate"),
    (INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID, InvoiceFiguresPreviewRequest, "retention_rate"),
    (INVOICE_ADD_OPERATION_DEFINITION_ID, InvoiceAddRequest, "iva_category"),
    (INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID, InvoiceFiguresPreviewRequest, "iva_category"),
    (_LEDGER_LIST_DEFINITION_ID, LedgerListRequest, "filters"),
)


@pytest.mark.parametrize(("definition_id", "model", "field"), _CASES)
def test_the_field_is_a_described_position_worded_in_every_language(
    definition_id: str, model: type[BaseModel], field: str
) -> None:
    worded = worded_model_json_schema(model)
    path = f"field.{field}.description"
    assert path in described_request_paths(worded)
    served = text_free_json_schema(worded)

    for language in _LANGUAGES:
        properties = worded_request_schema(definition_id, served, language=language)["properties"]
        assert isinstance(properties, dict)
        member = properties[field]
        assert isinstance(member, dict)
        assert member["description"] == lookup_translation(
            request_description_key(definition_id, path), locale=language
        )
        assert member["description"].strip()


@pytest.mark.parametrize(
    "definition_id", [INVOICE_ADD_OPERATION_DEFINITION_ID, INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID]
)
def test_the_retention_rate_words_state_it_is_a_fraction_in_every_language(definition_id: str) -> None:
    key = request_description_key(definition_id, "field.retention_rate.description")
    for language in _LANGUAGES:
        words = lookup_translation(key, locale=language)
        assert words is not None
        assert "0.15" in words
        assert "15 %" in words
        assert "retention_amount" in words


@pytest.mark.parametrize(
    "definition_id", [INVOICE_ADD_OPERATION_DEFINITION_ID, INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID]
)
def test_the_iva_words_name_the_describe_argument_that_lists_their_values_in_every_language(
    definition_id: str,
) -> None:
    line = {
        INVOICE_ADD_OPERATION_DEFINITION_ID: "InvoiceAddLine",
        INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID: "InvoiceFiguresPreviewLine",
    }[definition_id]
    # The category tokens are paged; the rate slots are listed whole.
    for path, argument in (
        ("field.iva_category.description", "`vocabulary_limit`"),
        (f"model.{line}.field.iva_rate.description", "`vocabulary=true`"),
    ):
        for language in _LANGUAGES:
            words = lookup_translation(request_description_key(definition_id, path), locale=language)
            assert words is not None
            assert "`payload_vocabulary`" in words and "`describe`" in words, (language, path)
            assert argument in words, (language, path)


def test_the_list_filter_words_name_exactly_the_keys_the_filter_grammar_accepts() -> None:
    from ...review.filter import LedgerReviewFilterKey

    key = request_description_key(_LEDGER_LIST_DEFINITION_ID, "field.filters.description")
    for language in _LANGUAGES:
        words = lookup_translation(key, locale=language)
        assert words is not None
        for accepted in LedgerReviewFilterKey:
            assert accepted.value in re.split(r"[\s,.:;]+", words)
