"""A catalogue decode answers each registry question once and still validates every invoice alike.

Decoding a catalogue shares one validation pass across its invoices, so a rate
or vocabulary answer given for one invoice is reused for the next invoice that
asks the identical question. These tests hold the decode to what each invoice
validates to on its own: the same values, the same JSON and the same set
fields, and the same refusal, including at the dates where a rate enters or
leaves force and after the same rate was already accepted on another date.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_boundary import authority_context
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.iva.rates import IVA_RATE_FACT_ID

from ....core.identity.documents import IdentityError
from .. import models
from ..catalogue import decode_authenticated_invoice_catalogue, load_invoice_catalogue_json
from ..enums import IvaRate
from ..errors import InvoiceValidationError
from ..models import Invoice, load_invoice_json
from ..validation_pass import invoice_validation_pass
from .invoice_catalogue_seed import (
    CENT,
    SLOT_FRACTIONS,
    TRANSITIONAL_WINDOWS,
    SeedCase,
    fields_set,
    seed_payload,
    seed_payloads,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture
def operation() -> Iterator[GovernedFactSource]:
    """Validate invoices under the generation-pinned authority production uses."""
    with bundled_indexed_authority().operation() as active:
        yield active


def _decode_alone(payload: Mapping[str, object], *, authority: GovernedFactSource) -> Invoice:
    return load_invoice_json(json.dumps(payload), authority=authority)


def _catalogue_key(payload: Mapping[str, object], *, authority: GovernedFactSource) -> str:
    return Invoice.model_validate(payload, context=authority_context(authority)).invoice_id


def _catalogue_json(payloads: list[dict[str, object]], *, authority: GovernedFactSource) -> str:
    entries = {_decode_alone(payload, authority=authority).invoice_id: payload for payload in payloads}
    assert len(entries) == len(payloads), "seeded invoices must not collide on identity"
    return json.dumps({"invoices": entries})


def _first_message(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return str(error.errors()[0]["msg"])
    return str(error)


def test_the_seed_reaches_every_slot_and_every_window_edge(operation: GovernedFactSource) -> None:
    """The identity below means nothing unless the seed exercises what changed."""
    payloads = seed_payloads()
    seen = {
        (str(line.iva_rate), invoice.operation_date or invoice.issued_at)
        for invoice in (_decode_alone(payload, authority=operation) for payload in payloads)
        for line in invoice.lines
    }
    assert {slot for slot, _on in seen} == set(SLOT_FRACTIONS)
    for slot, (start, end) in TRANSITIONAL_WINDOWS.items():
        assert (slot, start) in seen
        assert (slot, end) in seen
    assert len(payloads) > 50


def test_a_catalogue_decodes_each_invoice_to_what_it_validates_to_alone(operation: GovernedFactSource) -> None:
    """One shared pass yields the same values, JSON and set fields as one pass per invoice."""
    payloads = seed_payloads()
    catalogue = load_invoice_catalogue_json(_catalogue_json(payloads, authority=operation), authority=operation)

    assert len(catalogue) == len(payloads)
    for payload in payloads:
        alone = _decode_alone(payload, authority=operation)
        decoded = catalogue.get(alone.invoice_id)
        assert decoded is not None
        assert decoded == alone
        assert decoded.model_dump_json() == alone.model_dump_json()
        assert fields_set(decoded) == fields_set(alone)


def test_stored_invoices_read_one_by_one_in_one_pass_are_what_each_reads_alone(
    operation: GovernedFactSource,
) -> None:
    """A page reading stored invoices one at a time inside one pass gets what each invoice reads to alone."""
    alone = [_decode_alone(payload, authority=operation) for payload in seed_payloads()]
    stored = decode_authenticated_invoice_catalogue(
        {invoice.invoice_id: json.loads(invoice.model_dump_json()) for invoice in alone}, authority=operation
    )

    with invoice_validation_pass(operation) as memo:
        shared = [stored.get(invoice.invoice_id, authority=operation, memo=memo) for invoice in alone]

    assert len(alone) > 50
    for invoice, read in zip(alone, shared, strict=True):
        by_itself = stored.get(invoice.invoice_id, authority=operation)
        assert read is not None
        assert by_itself is not None
        assert read == by_itself
        assert read.model_dump_json() == by_itself.model_dump_json()
        assert fields_set(read) == fields_set(by_itself)


def test_the_catalogue_round_trips_through_its_own_json(operation: GovernedFactSource) -> None:
    """Re-decoding the dumped catalogue reproduces it exactly."""
    catalogue = load_invoice_catalogue_json(_catalogue_json(seed_payloads(), authority=operation), authority=operation)
    again = load_invoice_catalogue_json(catalogue.model_dump_json(), authority=operation)

    assert again == catalogue
    assert again.model_dump_json() == catalogue.model_dump_json()


def test_each_line_carries_the_statutory_fraction_of_its_devengo_date(operation: GovernedFactSource) -> None:
    """Every decoded cuota is the slot's own statutory fraction of the line's base."""
    catalogue = load_invoice_catalogue_json(_catalogue_json(seed_payloads(), authority=operation), authority=operation)

    for invoice in catalogue.values():
        for line in invoice.lines:
            fraction = SLOT_FRACTIONS[str(line.iva_rate)]
            expected = Decimal("0") if fraction is None else (line.subtotal * fraction).quantize(CENT, ROUND_HALF_UP)
            assert line.iva_amount == expected


def _first_spanish_day_of(rate_role: str) -> date:
    """Return the first devengo date the authority puts a Spanish rate of ``rate_role`` in force."""
    with bundled_indexed_authority().operation() as operation:
        variants = operation.governed_fact(IVA_RATE_FACT_ID).variants
    starts = [
        variant.valid_from
        for variant in variants
        if variant.valid_from is not None
        and {selector.name: selector.value for selector in variant.selectors}
        == {"member_state": "es", "kind": "reduced", "rate_role": rate_role}
    ]
    return min(starts)


# The 5 % slot first entered force for electricity supplies (RD-ley 11/2022
# art. 18, from 1 July 2022), before the 2023 foodstuff track.
_RATE_5_FIRST_DAY: Final = _first_spanish_day_of("coexisting-5")

_OUT_OF_WINDOW: Final = (
    ("RATE_5", _RATE_5_FIRST_DAY, _RATE_5_FIRST_DAY - timedelta(days=1)),
    ("RATE_5", date(2024, 9, 30), date(2024, 10, 1)),
    ("RATE_2", date(2024, 10, 1), date(2024, 9, 30)),
    ("RATE_2", date(2024, 12, 31), date(2025, 1, 1)),
    ("RATE_7.5", date(2024, 12, 31), date(2025, 1, 1)),
)


@pytest.mark.parametrize(("slot", "accepted_on", "refused_on"), _OUT_OF_WINDOW)
def test_a_rate_accepted_on_one_date_is_still_refused_the_day_it_is_not_in_force(
    slot: str, accepted_on: date, refused_on: date, operation: GovernedFactSource
) -> None:
    """An answer given for the in-force day is never reused for the day either side of the window."""
    accepted = seed_payload(SeedCase(1, accepted_on, (slot,)))
    refused = seed_payload(SeedCase(2, refused_on, (slot,)))
    with pytest.raises((ValidationError, InvoiceValidationError)) as alone:
        _decode_alone(refused, authority=operation)
    expected = f"line rate {slot} was not in force on {refused_on.isoformat()}"
    assert expected in _first_message(alone.value)

    entries = {
        _decode_alone(accepted, authority=operation).invoice_id: accepted,
        _catalogue_key(refused, authority=operation): refused,
    }
    with pytest.raises((ValidationError, InvoiceValidationError)) as in_catalogue:
        load_invoice_catalogue_json(json.dumps({"invoices": entries}), authority=operation)

    assert _first_message(in_catalogue.value) == _first_message(alone.value)


def test_an_operation_date_outside_the_window_is_refused_though_the_issue_date_differs(
    operation: GovernedFactSource,
) -> None:
    """The devengo is the operation date, and the pass keys its answer by that date."""
    inside = seed_payload(SeedCase(1, date(2024, 12, 31), ("RATE_2",), issued_offset=2))
    outside = seed_payload(SeedCase(2, date(2025, 1, 1), ("RATE_2",), issued_offset=1))
    entries = {
        _decode_alone(inside, authority=operation).invoice_id: inside,
        _catalogue_key(outside, authority=operation): outside,
    }

    with pytest.raises((ValidationError, InvoiceValidationError)) as caught:
        load_invoice_catalogue_json(json.dumps({"invoices": entries}), authority=operation)

    assert "line rate RATE_2 was not in force on 2025-01-01" in _first_message(caught.value)


def test_a_cuota_at_the_wrong_rate_is_refused_after_the_same_rate_was_accepted(
    operation: GovernedFactSource,
) -> None:
    """A memoised rate still meets each line's own arithmetic."""
    accepted = seed_payload(SeedCase(1, date(2024, 11, 15), ("RATE_7.5",)))
    wrong = seed_payload(SeedCase(2, date(2024, 11, 15), ("RATE_7.5",)))
    wrong_lines = wrong["lines"]
    assert isinstance(wrong_lines, list)
    wrong_line = dict(wrong_lines[0])
    wrong_line["iva_amount"] = str(Decimal(str(wrong_line["subtotal"])) * Decimal("0.10"))
    wrong["lines"] = [wrong_line]
    wrong["iva_total"] = wrong_line["iva_amount"]
    wrong["grand_total"] = str(Decimal(str(wrong["base_total"])) + Decimal(str(wrong_line["iva_amount"])))
    entries = {
        _decode_alone(accepted, authority=operation).invoice_id: accepted,
        _catalogue_key(wrong, authority=operation): wrong,
    }

    with pytest.raises((ValidationError, InvoiceValidationError)) as caught:
        load_invoice_catalogue_json(json.dumps({"invoices": entries}), authority=operation)

    assert "differs from subtotal * iva_rate" in _first_message(caught.value)


def test_an_invalid_tax_id_is_refused_naming_its_field_once_after_a_valid_one(
    operation: GovernedFactSource,
) -> None:
    """Refusals are raised afresh per invoice, so the field prefix is never applied twice."""
    valid = seed_payload(SeedCase(1, date(2025, 7, 7), ("RATE_21",)))
    invalid = seed_payload(SeedCase(2, date(2025, 7, 7), ("RATE_21",), counterparty=("B12345670", "ES")))
    with pytest.raises((ValidationError, InvoiceValidationError, IdentityError)) as alone:
        _decode_alone(invalid, authority=operation)
    entries = {_decode_alone(valid, authority=operation).invoice_id: valid, "f" * 64: invalid, "e" * 64: dict(invalid)}

    with pytest.raises((ValidationError, InvoiceValidationError, IdentityError)) as in_catalogue:
        load_invoice_catalogue_json(json.dumps({"invoices": entries}), authority=operation)

    message = _first_message(in_catalogue.value)
    assert message == _first_message(alone.value)
    assert message.count("counterparty_tax_id: ") == 1


def test_a_simplified_intra_community_supply_without_a_tax_id_is_refused_in_a_catalogue(
    operation: GovernedFactSource,
) -> None:
    """The applicability catalogue answered once still refuses every invoice it governs."""
    allowed = seed_payload(SeedCase(1, date(2025, 7, 7), ("RATE_21",), counterparty=(None, "ES")))
    allowed["invoice_class"] = "SIMPLIFICADA"
    refused = seed_payload(SeedCase(2, date(2025, 7, 7), ("EXEMPT",), counterparty=(None, "ES")))
    refused["invoice_class"] = "SIMPLIFICADA"
    refused["iva_category"] = "domestic_reverse_charge"
    with pytest.raises((ValidationError, InvoiceValidationError)) as alone:
        _decode_alone(refused, authority=operation)
    entries = {
        _decode_alone(allowed, authority=operation).invoice_id: allowed,
        _catalogue_key(refused, authority=operation): refused,
    }

    with pytest.raises((ValidationError, InvoiceValidationError)) as in_catalogue:
        load_invoice_catalogue_json(json.dumps({"invoices": entries}), authority=operation)

    assert _first_message(in_catalogue.value) == _first_message(alone.value)
    assert "counterparty_tax_id is required on a factura simplificada" in _first_message(alone.value)


def test_a_catalogue_key_that_is_not_its_invoice_id_is_refused(operation: GovernedFactSource) -> None:
    """The key check runs on the decoded invoice after the shared pass."""
    payload = seed_payload(SeedCase(1, date(2025, 7, 7), ("RATE_21",)))
    invoice_id = _decode_alone(payload, authority=operation).invoice_id

    with pytest.raises(ValidationError, match=f"does not match invoice_id '{invoice_id}'"):
        load_invoice_catalogue_json(json.dumps({"invoices": {"0" * 64: payload}}), authority=operation)


def test_a_stored_invoice_id_that_is_not_derived_from_its_content_is_refused(operation: GovernedFactSource) -> None:
    """The derived identity is recomputed for every invoice the pass decodes."""
    payload = seed_payload(SeedCase(1, date(2025, 7, 7), ("RATE_21",)))
    tampered = {**payload, "invoice_id": "0" * 64}

    with pytest.raises(ValidationError, match="invoice_id must match the stable hash derived"):
        load_invoice_catalogue_json(json.dumps({"invoices": {"0" * 64: tampered}}), authority=operation)


def test_one_pass_encloses_every_validator_of_an_invoice_and_of_a_catalogue(
    monkeypatch: pytest.MonkeyPatch, operation: GovernedFactSource
) -> None:
    """The line-rate and totals validators share one answer per slot and devengo date.

    The counter delegates to the real projection; it only observes how often
    the pass lets a question through.
    """
    real = models.iva_rate_percentage
    asked: list[tuple[str, date]] = []

    def counted(rate: IvaRate, on_date: date, *, authority: GovernedFactSource) -> Decimal | None:
        asked.append((str(rate), on_date))
        return real(rate, on_date, authority=authority)

    monkeypatch.setattr(models, "iva_rate_percentage", counted)
    on = date(2024, 11, 15)
    load_invoice_json(json.dumps(seed_payload(SeedCase(1, on, ("RATE_21", "RATE_21", "RATE_10")))), authority=operation)
    assert sorted(asked) == [("RATE_10", on), ("RATE_21", on)]

    asked.clear()
    payloads = [seed_payload(SeedCase(index, on, ("RATE_21",))) for index in range(1, 4)]
    entries = {load_invoice_json(json.dumps(payload), authority=operation).invoice_id: payload for payload in payloads}
    asked.clear()
    load_invoice_catalogue_json(json.dumps({"invoices": entries}), authority=operation)
    assert asked == [("RATE_21", on)]
