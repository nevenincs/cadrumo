"""``ledger classify`` of a net-of-withholding invoice stores it and says what is missing, in the operator's language.

The movement is written as stated and served marked: the command prints the
mark's sentence from the catalogue and carries it as a notice. Every case drives
the real ``aeat app ledger`` CLI against an isolated profile bucket through the
real persistence stack.
"""

from __future__ import annotations

import json
import re
from datetime import date

import pytest

from ....core.i18n.render import tr
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.gross_validation import (
    GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY,
    GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY,
)
from .cli_fixture_worlds import invoke_joined_cli as invoke_cached_cli
from .profile_world_fixtures import recorded_fx_isolated_backend

__all__ = ["recorded_fx_isolated_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

# A received invoice of 4000.00 plus 840.00 IVA, settled net of a 600.00 withholding.
_CASH = "4240.00"
_ACTIVITY_CATEGORY = "actividad_economica"


def _add_received_row() -> str:
    result = invoke_cached_cli(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            date(filing_year_envelope().horizon, 5, 2).isoformat(),
            "--amount",
            _CASH,
            "--direction",
            "INCOMING",
            "--description",
            "FACTURA 2026-04",
            "--counterparty",
            "Cliente SL",
            "--idempotency-key",
            "withholding-row",
        ],
    )
    assert result.exit_code == 0, result.output
    transaction_id = json.loads(result.output)["result"]["transaction_id"]
    assert isinstance(transaction_id, str)
    return transaction_id


def _classify(
    transaction_id: str,
    *extra: str,
    language: str = "en",
    as_json: bool = False,
    base: str = "4000",
    cuota: str = "840",
):
    arguments = ["--language", language]
    if as_json:
        arguments += ["--format", "json"]
    return invoke_cached_cli(
        [
            *arguments,
            "app",
            "ledger",
            "classify",
            transaction_id,
            "--classification",
            "BUSINESS",
            "--taxable-base",
            base,
            "--iva-rate",
            "0.21",
            "--iva-amount",
            cuota,
            *extra,
        ],
    )


def _words(text: str) -> str:
    return re.sub(r"\s+", " ", text)


@pytest.mark.parametrize("language", ["en", "es", "ca", "hu"])
def test_a_net_of_withholding_invoice_is_stored_with_the_catalogue_words_of_the_language(language: str) -> None:
    transaction_id = _add_received_row()

    classified = _classify(transaction_id, language=language)

    assert classified.exit_code == 0, classified.output
    output = _words(classified.output)
    assert _words(tr(GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY, locale=language)) in output
    for internal in ("taxable_base", "iva_amount", "recargo_amount", "!="):
        assert internal not in output


def test_the_stored_movement_and_its_notice_name_the_irpf_category() -> None:
    transaction_id = _add_received_row()

    classified = _classify(transaction_id, as_json=True)

    assert classified.exit_code == 0, classified.output
    answer = json.loads(classified.output)
    transaction = answer["result"]["transaction"]
    assert (transaction["taxable_base"], transaction["iva_amount"], transaction["irpf_category"]) == (
        "4000",
        "840",
        None,
    )
    assert transaction["amount_inconsistency"]["field"] == "irpf_category"
    (notice,) = [notice for notice in answer["notices"] if notice["code"] == "ledger.transaction.amount_inconsistency"]
    assert notice["message"] == tr(GROSS_NEEDS_WITHHOLDING_CATEGORY_LOCALE_KEY, locale="en")
    assert notice["context"] == {"transaction_id": transaction_id, "field": "irpf_category"}


def test_a_gap_no_category_explains_is_marked_on_the_base() -> None:
    transaction_id = _add_received_row()

    classified = _classify(transaction_id, as_json=True, base="1000", cuota="210")

    assert classified.exit_code == 0, classified.output
    mark = json.loads(classified.output)["result"]["transaction"]["amount_inconsistency"]
    assert mark["field"] == "taxable_base"
    assert mark["words"] == tr(
        GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY, locale="en", reconstituted="1210.00", expected="4240.00"
    )


def test_naming_the_category_classifies_the_same_invoice_without_a_mark() -> None:
    transaction_id = _add_received_row()

    classified = _classify(transaction_id, "--irpf-category", _ACTIVITY_CATEGORY, as_json=True)

    assert classified.exit_code == 0, classified.output
    transaction = json.loads(classified.output)["result"]["transaction"]
    assert transaction["irpf_category"] == _ACTIVITY_CATEGORY
    assert transaction["taxable_base"] == "4000"
    assert transaction["amount_inconsistency"] is None
