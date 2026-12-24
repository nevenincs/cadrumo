"""Ledger and evidence requests take any conforming decimal spelling and hold its canonical form."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..batch_update_contracts import LedgerBatchUpdatePreviewRequest, LedgerBatchUpdateRow
from ..classification_job_contracts import LedgerClassifyJobAcceptedProposal
from ..classify_requests import LedgerClassifyM210Options, LedgerClassifyPatch, LedgerClassifyRequest
from ..evidence_add_operation import LedgerEvidenceAddRequest, LedgerEvidenceAddStreamRequest
from ..evidence_mutation_operation import LedgerEvidenceUpdatePatch
from ..ledger_add_contracts import LedgerAddRequest
from ..llm_review_contracts import LedgerLlmReviewRequest
from ..llm_review_workflow import LlmReviewInvocationOrigin
from ..split_operation import LedgerSplitChildRequest
from ..update_contracts import LedgerUpdatePatch, LedgerUpdateRequest
from .ledger_input_rule_support import PROFILE

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SPELLINGS = [("0.0", "0"), ("2695.50", "2695.5"), ("2695.5", "2695.5"), ("100", "100")]


def _add(**values: str) -> LedgerAddRequest:
    return LedgerAddRequest.model_validate(
        {
            "profile_id": PROFILE,
            "booked_date": f"{_HORIZON}-04-15",
            "amount": "10.00",
            "direction": "OUTGOING",
            "description": "Office materials",
            **values,
        },
    )


def _evidence(**values: str) -> LedgerEvidenceAddRequest:
    return LedgerEvidenceAddRequest(
        profile_id=PROFILE, source_path="invoice.pdf", source_directory=str(Path.cwd()), **values
    )


@pytest.mark.parametrize(("typed", "held"), _SPELLINGS)
def test_ledger_add_holds_the_canonical_form_of_a_conforming_spelling(typed: str, held: str) -> None:
    request = _add(amount=typed, taxable_base=typed, iva_rate="0.21", iva_amount=typed, recargo_amount=typed)

    assert (request.amount, request.taxable_base, request.iva_amount, request.recargo_amount) == (held,) * 4


@pytest.mark.parametrize("field", ["amount", "taxable_base", "iva_amount"])
def test_ledger_add_still_refuses_a_thousands_looking_amount(field: str) -> None:
    with pytest.raises(ValidationError, match=f"{field} is an amount in cents.*reads as a thousands group"):
        _add(**{field: "1.000"})


def test_ledger_add_still_names_the_magnitude_rule_for_a_negative_amount_and_keeps_a_signed_base() -> None:
    with pytest.raises(ValidationError, match="non-negative magnitude"):
        _add(amount="-1")

    assert _add(taxable_base="-5.50").taxable_base == "-5.5"


@pytest.mark.parametrize(("typed", "held"), _SPELLINGS)
def test_evidence_add_holds_the_canonical_form_of_a_conforming_spelling(typed: str, held: str) -> None:
    request = _evidence(taxable_base=typed, iva_rate="21.00", iva_amount=typed)

    assert (request.taxable_base, request.iva_rate, request.iva_amount) == (held, "21", held)


def test_evidence_add_stream_request_normalises_the_same_way() -> None:
    request = LedgerEvidenceAddStreamRequest(profile_id=PROFILE, source_path="invoice.pdf", taxable_base="2695.50")

    assert request.taxable_base == "2695.5"


def test_evidence_add_still_refuses_a_thousands_looking_amount_and_names_a_negative_one() -> None:
    with pytest.raises(ValidationError, match="canonical non-negative decimal text"):
        _evidence(taxable_base="1.000")
    with pytest.raises(ValidationError, match="taxable_base is negative"):
        _evidence(taxable_base="-1")
    with pytest.raises(ValidationError, match="iva_rate must use canonical non-negative decimal text"):
        _evidence(iva_rate="-1")
    with pytest.raises(ValidationError, match="must not exceed 100"):
        _evidence(iva_rate="100.50")


@pytest.mark.parametrize(("typed", "held"), _SPELLINGS)
def test_evidence_update_holds_the_canonical_form_of_a_conforming_spelling(typed: str, held: str) -> None:
    patch = LedgerEvidenceUpdatePatch(taxable_base=typed, iva_rate="21.0", iva_amount=typed)

    assert (patch.taxable_base, patch.iva_rate, patch.iva_amount) == (held, "21", held)


def test_evidence_update_still_refuses_negative_and_over_one_hundred() -> None:
    with pytest.raises(ValidationError, match="taxable_base is negative"):
        LedgerEvidenceUpdatePatch(taxable_base="-1")
    with pytest.raises(ValidationError, match="iva_rate must not exceed one hundred per cent"):
        LedgerEvidenceUpdatePatch(iva_rate="100.01")


@pytest.mark.parametrize(("typed", "held"), _SPELLINGS)
def test_classify_patch_holds_the_canonical_form_of_a_conforming_spelling(typed: str, held: str) -> None:
    patch = LedgerClassifyPatch(business_classification="BUSINESS", iva_rate="0.210", iva_amount=typed)

    assert patch.iva_amount == held
    assert patch.iva_rate == "0.21"


@pytest.mark.parametrize("field", ["taxable_base", "iva_amount", "recargo_amount"])
def test_classify_patch_still_refuses_what_is_not_a_cent_amount(field: str) -> None:
    for bad in ("1.000", "10.1234", "-1"):
        with pytest.raises(ValidationError, match="canonical decimal text"):
            LedgerClassifyPatch.model_validate({"business_classification": "BUSINESS", field: bad})


@pytest.mark.parametrize("field", ["iva_rate", "business_pct"])
def test_classify_patch_still_bounds_a_fraction_to_the_unit_interval(field: str) -> None:
    with pytest.raises(ValidationError, match=r"within 0\.\.1"):
        LedgerClassifyPatch.model_validate({"business_classification": "MIXED", field: "21"})


def test_classify_m210_options_hold_the_canonical_form() -> None:
    options = LedgerClassifyM210Options(gross_income_amount="1500.50", applicable_rate="0.1900")

    assert (options.gross_income_amount, options.applicable_rate) == ("1500.5", "0.19")
    with pytest.raises(ValidationError, match="M210 gross_income_amount must use canonical decimal text"):
        LedgerClassifyM210Options(gross_income_amount="1.000")
    with pytest.raises(ValidationError, match=r"within 0\.\.1"):
        LedgerClassifyM210Options(applicable_rate="1.5")


def _classify_request(fields: tuple[str, ...]) -> LedgerClassifyRequest:
    return LedgerClassifyRequest.model_validate(
        {
            "profile_id": PROFILE,
            "transaction_id": "a" * 12,
            "patch": {"business_classification": "BUSINESS", "taxable_base": "10.00", "notes": "reason"},
            "patch_fields": fields,
        }
    )


def test_classify_patch_fields_are_sorted_at_the_boundary_in_whatever_order_they_arrive() -> None:
    sorted_request = _classify_request(("business_classification", "notes", "taxable_base"))
    unsorted_request = _classify_request(("taxable_base", "business_classification", "notes"))

    assert unsorted_request.patch_fields == ("business_classification", "notes", "taxable_base")
    assert unsorted_request == sorted_request


def test_classify_patch_fields_still_refuse_a_duplicate_and_an_unknown_field() -> None:
    with pytest.raises(ValidationError, match="unique supported fields"):
        _classify_request(("business_classification", "notes", "notes", "taxable_base"))
    with pytest.raises(ValidationError):
        _classify_request(("business_classification", "not_a_field"))


@pytest.mark.parametrize(("typed", "held"), [("0.0", "0"), ("2695.50", "2695.5"), ("-12.30", "-12.3")])
def test_split_child_amount_holds_the_canonical_form(typed: str, held: str) -> None:
    assert LedgerSplitChildRequest(amount=typed, description="part").amount == held


def test_split_child_amount_still_refuses_non_canonical_grammar() -> None:
    for bad in ("1e3", "1,5", "+5", "1.0e2"):
        with pytest.raises(ValidationError):
            LedgerSplitChildRequest(amount=bad, description="part")


_UPDATE_AMOUNTS = (
    "amount",
    "taxable_base",
    "iva_amount",
    "taxable_base_eur",
    "iva_amount_eur",
    "recargo_amount_eur",
)


def _update(**values: str) -> LedgerUpdateRequest:
    return LedgerUpdateRequest.model_validate(
        {"profile_id": PROFILE, "transaction_id": "a" * 12, "patch": values, "patch_fields": tuple(values)}
    )


@pytest.mark.parametrize("field", _UPDATE_AMOUNTS)
def test_an_update_written_with_two_decimals_is_the_same_request_as_one_written_without_the_zero(field: str) -> None:
    padded, plain = _update(**{field: "84.50"}), _update(**{field: "84.5"})

    assert getattr(padded.patch, field) == "84.5"
    assert padded == plain
    assert padded.model_dump_json() == plain.model_dump_json()


def test_an_update_holds_a_rate_without_its_trailing_zeros() -> None:
    assert _update(iva_rate="0.210").patch.iva_rate == "0.21"


@pytest.mark.parametrize("text", ["84.500", "84.505", "84.5055", "1084.500", "84,50", "8e1"])
@pytest.mark.parametrize("field", _UPDATE_AMOUNTS)
def test_an_update_still_refuses_a_third_decimal_a_thousands_reading_and_other_grammar(field: str, text: str) -> None:
    with pytest.raises(ValidationError):
        LedgerUpdatePatch.model_validate({field: text})


@pytest.mark.parametrize("field", ["amount", "taxable_base_eur", "iva_amount_eur", "recargo_amount_eur"])
def test_an_update_still_refuses_a_negative_magnitude_however_it_is_written(field: str) -> None:
    with pytest.raises(ValidationError, match="non-negative magnitude"):
        LedgerUpdatePatch.model_validate({field: "-84.50"})


def _batch(**values: str) -> LedgerBatchUpdatePreviewRequest:
    row = {
        "transaction_id": "a" * 64,
        "expected_modified_at": f"{_HORIZON}-04-15T10:00:00+00:00",
        "properties": {"fields": tuple(values), **values},
    }
    return LedgerBatchUpdatePreviewRequest.model_validate({"profile_id": PROFILE, "rows": (row,)})


def test_a_batch_edit_is_the_same_request_however_its_decimals_are_written() -> None:
    padded = _batch(taxable_base="84.50", iva_amount="17.70", iva_rate="0.210", business_pct="0.50")

    assert padded == _batch(taxable_base="84.5", iva_amount="17.7", iva_rate="0.21", business_pct="0.5")
    properties = padded.rows[0].properties
    assert (properties.taxable_base, properties.iva_amount, properties.iva_rate, properties.business_pct) == (
        "84.5",
        "17.7",
        "0.21",
        "0.5",
    )


@pytest.mark.parametrize("text", ["84.500", "84.505", "84,50"])
def test_a_batch_edit_still_refuses_what_a_correction_refuses(text: str) -> None:
    with pytest.raises(ValidationError):
        _batch(taxable_base=text)


def test_a_batch_row_whose_share_is_no_number_keeps_it_for_the_refusal_of_that_row() -> None:
    row: LedgerBatchUpdateRow = _batch(business_pct="half").rows[0]

    assert row.properties.business_pct == "half"


@pytest.mark.parametrize(("typed", "held"), [("0.50", "0.5"), ("1.00", "1"), ("0.5", "0.5")])
def test_a_reviewed_share_holds_its_canonical_form(typed: str, held: str) -> None:
    accepted = LedgerClassifyJobAcceptedProposal(
        movement_id="a" * 64, movement_revision_id="revision", business_pct=typed
    )
    review = LedgerLlmReviewRequest(
        profile_id=PROFILE,
        transaction_id="a" * 64,
        mode="classification",
        origin=LlmReviewInvocationOrigin.CLASSIFY_LLM_APPLY,
        business_pct=typed,
    )

    assert (accepted.business_pct, review.business_pct) == (held, held)


def test_a_reviewed_share_outside_the_unit_interval_is_still_refused() -> None:
    with pytest.raises(ValidationError, match=r"within 0\.\.1"):
        LedgerClassifyJobAcceptedProposal(movement_id="a" * 64, movement_revision_id="revision", business_pct="1.50")
