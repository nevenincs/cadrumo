"""A row whose cuota is not its base at its tipo is named, and its sentence carries its own figures.

The note says which movement was left out, by its date, description and amount,
and that its cuota is the field to look at. The issue's sentence states the four
figures in the filer's language.

Expected sentences are written out by hand: base 100.00 at 21% gives 21.00, and the
row records 25.00. Real-behaviour: real :class:`Transaction` rows through the real
IVA ledger classifier and the real source diagnostic projection. No mocks.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.config import override_settings
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.models import TransactionCatalogue
from ..iva_ledger import IvaLedgerAggregationIssue, IvaLedgerAggregationIssueReason
from ..modelo_bindings_iva import left_out_iva_movement_diagnostics, selected_scope_iva_evidence_diagnostics
from .iva_authority_support import aggregate_iva_ledger_observations
from .iva_ledger_row_support import uncategorised_sale_row

_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_PERIOD = Period.from_year_and_code(_YEAR, "4T")
_ON = date(_YEAR, 11, 6)

_FIGURES = ("100.00 EUR", "21%", "21.00 EUR", "25.00 EUR")


def _issues(*, base: str, rate: str, cuota: str) -> tuple[IvaLedgerAggregationIssue, ...]:
    row = uncategorised_sale_row(
        "row-figures", booked=_ON, base=Decimal(base), iva_rate=Decimal(rate), iva_amount=Decimal(cuota)
    )
    catalogue = TransactionCatalogue.model_validate({"transactions": {row.transaction_id: row}})
    return tuple(aggregate_iva_ledger_observations(catalogue, period=_PERIOD).issues)


@pytest.mark.parametrize("language", [language.value for language in OutputLanguage])
def test_the_sentence_carries_base_rate_expected_and_recorded_cuota_in_the_requested_language(language: str) -> None:
    with override_settings(cadrumo_output_language=language):
        (issue,) = _issues(base="100.00", rate="0.21", cuota="25.00")

    assert issue.reason is IvaLedgerAggregationIssueReason.INCONSISTENT_AMOUNTS
    assert issue.inconsistent_field == "iva_amount"
    for figure in _FIGURES:
        assert figure in issue.detail


def test_the_note_names_the_movement_and_its_cuota_and_is_no_evidence_failure() -> None:
    issues = _issues(base="100.00", rate="0.21", cuota="25.00")

    assert selected_scope_iva_evidence_diagnostics(issues, resolver_id="ledger_iva_aggregation") == ()
    (diagnostic,) = left_out_iva_movement_diagnostics(issues, resolver_id="ledger_iva_aggregation")
    assert diagnostic.reason == "ledger_movement_incomplete"
    assert diagnostic.source_ref == f"transaction:{issues[0].transaction_id}"
    assert diagnostic.fact is not None
    assert diagnostic.fact.sentence is CalculationNoteSentence.LEDGER_MOVEMENT_LEFT_OUT
    assert dict(diagnostic.fact.values) == {
        "row_date": _ON.isoformat(),
        "row_description": "venta row-figures",
        "row_amount": "125.00",
        "row_currency": "EUR",
        "movement_gap": "inconsistent_iva_amount",
    }


def test_the_sentence_is_worded_in_each_language() -> None:
    expected = {
        "en": "Declared IVA cuota 25.00 EUR does not match base 100.00 EUR at rate 21%, which gives 21.00 EUR.",
        "es": "La cuota de IVA declarada 25.00 EUR no coincide con la base 100.00 EUR al tipo 21%, que da 21.00 EUR.",
        "ca": "La quota d'IVA declarada 25.00 EUR no coincideix amb la base 100.00 EUR al tipus 21%, que dona 21.00 EUR.",
        "hu": "A megadott 25.00 EUR IVA-összeg nem egyezik a(z) 100.00 EUR alap és a(z) 21% kulcs szorzatával, "
        "ami 21.00 EUR.",
    }
    for language, sentence in expected.items():
        with override_settings(cadrumo_output_language=language):
            (issue,) = _issues(base="100.00", rate="0.21", cuota="25.00")
        assert issue.detail.startswith(sentence), language


def test_a_rate_stored_with_trailing_zeros_is_a_plain_percentage() -> None:
    with override_settings(cadrumo_output_language="en"):
        (issue,) = _issues(base="200.00", rate="0.1000", cuota="25.00")

    assert "at rate 10%," in issue.detail
    assert "20.00 EUR" in issue.detail


def test_a_cent_of_difference_raises_no_finding_and_two_cents_do() -> None:
    assert _issues(base="100.00", rate="0.21", cuota="21.01") == ()
    assert [issue.reason for issue in _issues(base="100.00", rate="0.21", cuota="21.02")] == [
        IvaLedgerAggregationIssueReason.INCONSISTENT_AMOUNTS
    ]


def test_an_evidence_failure_keeps_its_technical_marker_and_names_no_language() -> None:
    issue = IvaLedgerAggregationIssue(
        transaction_id="t-1",
        reason=IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT,
        detail="no document",
    )
    (diagnostic,) = selected_scope_iva_evidence_diagnostics((issue,), resolver_id="ledger_iva_aggregation")

    assert diagnostic.message == "selected-scope IVA evidence failure: missing_deduction_import_document"
    assert diagnostic.message_language is None
