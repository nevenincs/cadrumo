"""The words of ``ledger.add`` and ``ledger.list`` name what a caller needs to fill a field, in every language."""

from __future__ import annotations

import re
from uuid import UUID

import pytest

from ....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from ....core.i18n.render import lookup_translation
from ....core.ledger_sort import LedgerSortField, LedgerSortOrder
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...operations.request_schema_wording import request_description_key
from ...reference_catalogue import read_ledger_categories
from ..entry_options_operation import LEDGER_ENTRY_OPTIONS_OPERATION_DEFINITION_ID, ledger_entry_options
from ..ledger_add_contracts import LEDGER_ADD_OPERATION_DEFINITION_ID
from ..list_operation import LEDGER_LIST_OPERATION_DEFINITION_ID

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _words(definition_id: str, path: str, language: str) -> str:
    words = lookup_translation(request_description_key(definition_id, path), locale=language)
    assert words is not None, (path, language)
    return words


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_the_add_words_state_the_forms_the_schema_cannot(language: str) -> None:
    assert "YYYY-MM-DD" in _words(LEDGER_ADD_OPERATION_DEFINITION_ID, "field.booked_date.description", language)
    assert "direction" in _words(LEDGER_ADD_OPERATION_DEFINITION_ID, "field.amount.description", language)
    share = _words(LEDGER_ADD_OPERATION_DEFINITION_ID, "field.business_pct.description", language)
    assert re.findall(r"\d+(?:\.\d+)?", share) == ["0", "1", "0.5"]


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_the_net_paid_pairing_is_stated_once_and_names_where_its_values_are_read(language: str) -> None:
    category = _words(LEDGER_ADD_OPERATION_DEFINITION_ID, "field.category_id.description", language)
    withholding = _words(LEDGER_ADD_OPERATION_DEFINITION_ID, "field.irpf_category.description", language)

    assert re.findall(r"`([^`]+)`", category).count(LEDGER_ENTRY_OPTIONS_OPERATION_DEFINITION_ID) == 1
    assert {"`spending_category`", "`categories`", "`authority`"} <= set(re.findall(r"`[^`]+`", category))
    assert "deduction_fact_kind" in category and category.count("irpf_category") == 2
    assert "category_id" not in withholding


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
@pytest.mark.parametrize(
    "field", ["iva_vehicle_use", "concepto_capital_mobiliario", "art_104_tres_exclusion", "input_classification"]
)
def test_a_declared_use_names_the_list_its_values_are_read_from(
    field: str, language: str, authority_operation: PinnedAuthorityOperation
) -> None:
    served = {item.family for item in ledger_entry_options(UUID(int=1), operation=authority_operation).families}
    named = re.findall(r"`([^`]+)`", _words(LEDGER_ADD_OPERATION_DEFINITION_ID, f"field.{field}.description", language))

    assert sorted(named) == sorted([field, LEDGER_ENTRY_OPTIONS_OPERATION_DEFINITION_ID])
    assert field in served


def test_the_categories_the_words_point_to_carry_the_net_paid_pairs(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    net_paid = [
        row for row in read_ledger_categories(operation=authority_operation).irpf_categories if row.net_paid_invoice
    ]

    assert net_paid and all(row.related_category_ids for row in net_paid)


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_the_sort_words_name_every_choice_and_nothing_of_the_code(language: str) -> None:
    fields = _words(LEDGER_LIST_OPERATION_DEFINITION_ID, "model.LedgerSortField.summary", language)
    order = _words(LEDGER_LIST_OPERATION_DEFINITION_ID, "model.LedgerSortOrder.summary", language)

    assert sorted(re.findall(r"`([^`]+)`", fields)) == sorted(member.value for member in LedgerSortField)
    assert re.findall(r"`([^`]+)`", order) == [member.value for member in LedgerSortOrder]
    assert "sort_by" in order and "transaction_id" in order
