"""The stored invoice a document may already be, across each rule and boundary."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Final, cast

import pytest

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...iva.schema import InvoiceKind
from ..duplicates import LikelyDuplicate, invoice_with_same_issuer_number, likely_duplicate_invoice
from ..models import Invoice
from .duplicate_recording_support import recorded_duplicate_answer, stored_invoice
from .payment_matching_support import build_invoice

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_QUESTIONS: Final = (
    Path(__file__).resolve().parents[5] / "dev/fixtures/ledger-recording-questions/ledgerInvoiceDuplicate.json"
)
_ASKED: Final = json.loads(_QUESTIONS.read_text(encoding="utf-8"))

#: What each committed question must answer, worked from the rules: a stated number matches under the same
#: tax id, or under none stated, in the same direction; without a number the party, day and total must all
#: agree, and nothing stated matches nothing.
_EXPECTED: Final[dict[str, tuple[str | None, str | None]]] = {
    "the number comes first": ("b-same-number", "number"),
    "the party, day and total where no number matches": (None, None),
    "a number under a disagreeing tax id is not one": (None, None),
    "a number with no stated tax id is one": ("b-same-number", "number"),
    "the other direction is not one": (None, None),
    "another day is not one": (None, None),
    "no stated total is not one": (None, None),
    "nothing stated is not one": (None, None),
}


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def test_the_committed_questions_are_the_ones_the_expectations_state() -> None:
    assert sorted(entry["name"] for entry in _ASKED["answers"]) == sorted(_EXPECTED)


@pytest.mark.parametrize("entry", _ASKED["answers"], ids=lambda entry: entry["name"])
def test_every_committed_question_is_answered_as_the_rules_say(entry: dict[str, object]) -> None:
    question = cast(dict[str, str | None], entry["question"])
    invoice_id, basis = _EXPECTED[cast(str, entry["name"])]

    assert recorded_duplicate_answer(_ASKED["invoices"], question) == {"invoice_id": invoice_id, "basis": basis}


def _party_day_total_check(invoice_number: str | None) -> LikelyDuplicate | None:
    stored = stored_invoice(
        {
            "invoice_id": "a",
            "kind": "received",
            "invoice_number": "X-1",
            "counterparty_tax_id": "B00015016",
            "issued_at": f"{_HORIZON}-02-01",
            "grand_total": "121.00",
        }
    )
    return likely_duplicate_invoice(
        (stored,),
        kind=InvoiceKind.RECEIVED,
        invoice_number=invoice_number,
        counterparty_tax_id="b-00015016",
        invoice_date=date(_HORIZON, 2, 1),
        grand_total=Decimal("121"),
    )


def test_an_unnumbered_document_with_the_same_total_written_differently_names_the_stored_number() -> None:
    found = _party_day_total_check(None)

    assert found is not None
    assert (found.basis, found.matched_invoice_number, found.same_number) == ("party_day_total", "X-1", False)


def test_another_stated_number_of_the_same_party_day_and_total_is_another_invoice() -> None:
    # RD 1619/2012 art. 6.1.a: an issuer numbers each invoice uniquely within its series.
    assert _party_day_total_check("X-2") is None


def _issuer_check(
    stored: Invoice,
    *,
    number: str = "N-1",
    series: str | None = None,
    tax_id: str | None = "B00015073",
    name: str = "Papeleria Trazo SL",
    kind: InvoiceKind = InvoiceKind.RECEIVED,
    own_id: str = "not-stored",
) -> Invoice | None:
    return invoice_with_same_issuer_number(
        (stored,),
        kind=kind,
        series=series,
        invoice_number=number,
        counterparty_tax_id=tax_id,
        counterparty_name=name,
        excluding_invoice_id=own_id,
    )


def test_a_number_the_issuer_used_is_found_whatever_the_currency_case_or_punctuation() -> None:
    stored = build_invoice("N-1", currency="USD", issued=f"{_HORIZON}-01-05")

    assert _issuer_check(stored, number="n 1") is stored


def test_the_same_number_of_another_tax_id_another_kind_or_another_series_is_not_the_issuers() -> None:
    stored = build_invoice("N-1")

    assert _issuer_check(stored, tax_id="B00015016") is None
    assert _issuer_check(stored, kind=InvoiceKind.ISSUED) is None
    assert _issuer_check(stored, series="A") is None


def test_where_a_side_states_no_tax_id_the_counterparty_name_decides() -> None:
    stored = build_invoice("N-1")

    assert _issuer_check(stored, tax_id=None, name="papeleria trazo sl") is stored
    assert _issuer_check(stored, tax_id=None, name="Otro Proveedor SL") is None
    assert _issuer_check(stored, tax_id="B00015073", name="Otro Proveedor SL") is stored


def test_the_invoice_itself_is_not_another_record_of_its_number() -> None:
    stored = build_invoice("N-1")

    assert _issuer_check(stored, own_id=stored.invoice_id) is None
