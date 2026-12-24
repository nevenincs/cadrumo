"""An authenticated stored catalogue reads to what full validation reads, minus one re-derivation.

The stored form is what the repository writes: a fully validated catalogue
dumped to JSON. A read through :func:`decode_authenticated_invoice_catalogue`
must return, invoice for invoice, the same values, JSON and set fields as
:class:`InvoiceCatalogue` full validation of those bytes. It skips exactly one
check, re-deriving the stored invoice id; every dated registry rule, the
totals and every structural constraint still refuse. Nothing outside the
entry point reaches that skip.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final, override

import pytest
from pydantic import TypeAdapter, ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_boundary import GovernedValidationMemo
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource

from ...iva.schema import InvoiceKind
from ..catalogue import (
    InvoiceCatalogue,
    StoredInvoiceCatalogue,
    decode_authenticated_invoice_catalogue,
    load_invoice_catalogue_json,
)
from ..errors import InvoiceValidationError
from ..models import Invoice, load_invoice, load_invoice_json
from .invoice_catalogue_seed import TRANSITIONAL_WINDOWS, SeedCase, fields_set, seed_payload, seed_payloads

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture
def operation() -> Iterator[GovernedFactSource]:
    """Validate invoices under the generation-pinned authority production uses."""
    with bundled_indexed_authority().operation() as active:
        yield active


_BUCKET: Final = "00000000-0000-4000-8000-0000000000aa"


def _rich_payloads() -> list[dict[str, object]]:
    """Invoices carrying the optional facts the statute seed does not rotate through."""
    payloads: list[dict[str, object]] = []
    exempt_supply = seed_payload(
        SeedCase(
            900,
            date(2025, 5, 5),
            ("EXEMPT",),
            counterparty=("DE123456789", "DE"),
            extra={
                "iva_category": "intra_community_supply",
                "counterparty_identification_state": "de",
                "operation_type": "E",
                "legal_mentions": ["REVERSE_CHARGE"],
                "exemption_reference": "Art. 25 LIVA",
                "bucket_id": _BUCKET,
            },
        )
    )
    payloads.append(exempt_supply)
    payloads.append(
        seed_payload(
            SeedCase(
                901,
                date(2025, 6, 6),
                ("RATE_21",),
                kind="received",
                extra={
                    "provenance": {
                        "source_path": "facturas.csv",
                        "source_sha256": "c" * 64,
                        "source_row_index": 4,
                        "source_format": "csv",
                        "ingested_at": "2025-06-07T08:09:10+00:00",
                        "provider_name": "bulk-invoice-import",
                    },
                    "payment_id": "D" * 64,
                    "issuer_address": "  Calle Mayor 1, Madrid  ",
                    "recipient_address": "Avenida Diagonal 2, Barcelona",
                    "is_subvencion_ayuda": False,
                    "outside_economic_activity": True,
                },
            )
        )
    )
    payloads.append(
        seed_payload(
            SeedCase(
                902,
                date(2025, 8, 8),
                ("RATE_21",),
                extra={
                    "collected_on_behalf_of_tax_id": "B00015016",
                    "collected_on_behalf_of_name": "Colegiado Ejemplo",
                    "payment_status": "PARTIALLY_PAID",
                    "operation_date_role": "",
                },
            )
        )
    )
    return payloads


def _stored_json(payloads: list[dict[str, object]], *, authority: GovernedFactSource) -> str:
    """Return the bytes the repository would store for ``payloads``: validated, then dumped."""
    invoices = [load_invoice_json(json.dumps(payload), authority=authority) for payload in payloads]
    catalogue = InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices})
    assert len(catalogue) == len(payloads), "seeded invoices must not collide on identity"
    return catalogue.model_dump_json()


_STORED_DOCUMENT: Final = TypeAdapter(dict[str, dict[str, dict[str, object]]])


def _stored_records(stored: str) -> dict[str, dict[str, object]]:
    return _STORED_DOCUMENT.validate_json(stored)["invoices"]


def _seeds() -> list[list[dict[str, object]]]:
    """The statute seed, the rich invoices, and three reordered strided subsets of both."""
    everything = seed_payloads() + _rich_payloads()
    variants = [seed_payloads(), _rich_payloads()]
    for offset, stride in ((0, 2), (1, 3), (2, 5)):
        variants.append(list(reversed(everything[offset::stride])))
    return variants


@pytest.mark.parametrize("seed_index", range(5))
def test_an_authenticated_read_equals_full_validation_of_the_same_bytes(
    seed_index: int, operation: GovernedFactSource
) -> None:
    """Values, JSON, set fields and order agree with full validation for every invoice."""
    stored = _stored_json(_seeds()[seed_index], authority=operation)
    full = load_invoice_catalogue_json(stored, authority=operation)
    trusted = decode_authenticated_invoice_catalogue(_stored_records(stored), authority=operation)

    assert trusted.invoice_ids() == tuple(full.invoices)
    assert len(trusted) == len(full)
    for invoice_id in trusted.invoice_ids():
        read = trusted.require(invoice_id, authority=operation)
        expected = full.invoices[invoice_id]
        assert read == expected
        assert read.model_dump_json() == expected.model_dump_json()
        assert fields_set(read) == fields_set(expected)
        assert trusted.get(invoice_id, authority=operation) == expected
    assert trusted.values(authority=operation) == tuple(full.values())
    for kind in InvoiceKind:
        assert trusted.values(kind=kind, authority=operation) == tuple(
            invoice for invoice in full.values() if invoice.kind is kind
        )


def test_the_rich_seed_reaches_the_facts_the_statute_seed_does_not(operation: GovernedFactSource) -> None:
    """The parity above means nothing for a field no seeded invoice sets."""
    invoices = list(
        load_invoice_catalogue_json(_stored_json(_rich_payloads(), authority=operation), authority=operation).values()
    )
    assert any(invoice.counterparty_identification_state is not None for invoice in invoices)
    assert any(invoice.legal_mentions for invoice in invoices)
    assert any(invoice.iva_category is not None for invoice in invoices)
    assert any(invoice.provenance is not None for invoice in invoices)
    assert any(invoice.collected_on_behalf_of_tax_id is not None for invoice in invoices)
    assert any(invoice.bucket_id == _BUCKET for invoice in invoices)


def _one_stored_record(case: SeedCase, *, authority: GovernedFactSource) -> tuple[str, dict[str, object]]:
    records = _stored_records(_stored_json([seed_payload(case)], authority=authority))
    ((invoice_id, record),) = records.items()
    return invoice_id, record


def test_the_stored_id_is_not_re_derived_but_every_other_path_derives_it(operation: GovernedFactSource) -> None:
    """The one skipped check: an id no longer derived from its fields reads only through the entry point."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    record["invoice_number"] = "PASS-9999"

    read = decode_authenticated_invoice_catalogue({invoice_id: record}, authority=operation).require(
        invoice_id, authority=operation
    )
    assert read.invoice_id == invoice_id
    assert read.invoice_number == "PASS-9999"

    derived = "invoice_id must match the stable hash derived from identity fields"
    with pytest.raises(ValidationError, match=derived):
        load_invoice(record, authority=operation)
    with pytest.raises(ValidationError, match=derived):
        Invoice.model_validate(record, context={"authenticated": True})
    with pytest.raises(ValidationError, match=derived):
        load_invoice_json(json.dumps(record), authority=operation)
    with pytest.raises(ValidationError, match=derived):
        load_invoice_catalogue_json(json.dumps({"invoices": {invoice_id: record}}), authority=operation)


def test_a_stored_view_cannot_be_built_outside_the_entry_point() -> None:
    """Constructing the view directly would trust records no store authenticated."""
    with pytest.raises(TypeError, match="decode_authenticated_invoice_catalogue"):
        StoredInvoiceCatalogue({}, authority=pinned_operation_for_tests())
    with pytest.raises(TypeError, match="decode_authenticated_invoice_catalogue"):
        StoredInvoiceCatalogue({}, _authenticated=object(), authority=pinned_operation_for_tests())


def _refusal_of(invoice_id: str, record: dict[str, object], *, authority: GovernedFactSource) -> str:
    with pytest.raises(InvoiceValidationError) as caught:
        decode_authenticated_invoice_catalogue({invoice_id: record}, authority=authority).require(
            invoice_id, authority=authority
        )
    return str(caught.value.__cause__)


def test_a_rate_not_in_force_on_the_devengo_date_is_still_refused(operation: GovernedFactSource) -> None:
    """Dated registry rules are kept: a 2 % line on a 2025 devengo date refuses."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2024, 11, 15), ("RATE_2",)), authority=operation)
    record["issued_at"] = "2025-02-03"

    assert "line rate RATE_2 was not in force on 2025-02-03" in _refusal_of(invoice_id, record, authority=operation)


def test_totals_that_do_not_reconstitute_are_still_refused(operation: GovernedFactSource) -> None:
    """The totals reconstitution is kept."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    record["grand_total"] = str(Decimal(str(record["grand_total"])) + Decimal("1.00"))

    assert "grand_total must equal base_total + iva_total" in _refusal_of(invoice_id, record, authority=operation)


def test_registry_vocabulary_and_identifier_rules_are_still_refused(operation: GovernedFactSource) -> None:
    """An undeclared category and a failed NIF checksum refuse on the authenticated read too."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    unknown_category = {**record, "iva_category": "not_a_registry_category"}
    assert "iva_category must be an IvaCategory" in _refusal_of(invoice_id, unknown_category, authority=operation)

    bad_checksum = {**record, "counterparty_tax_id": "B12345670"}
    assert "counterparty_tax_id" in _refusal_of(invoice_id, bad_checksum, authority=operation)


class _Forgetful(GovernedValidationMemo):
    """A memo that remembers nothing, so every question is put to the registry."""

    @override
    def answer_once[**P, R](self, projection: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
        return projection(*args, **kwargs)

    @override
    def answer_once_per_edition[**P, R](
        self, facts: tuple[str, ...], projection: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        return projection(*args, **kwargs)


def test_an_invoice_judged_from_remembered_answers_is_judged_as_one_asked_about_afresh(
    operation: GovernedFactSource,
) -> None:
    """Reading a whole catalogue in one pass gives each invoice the verdict it gets with nothing remembered.

    Each invoice is also stored once more with a category the registry does not declare, and once
    more with a date its rate or its facts may not fit, so accepted and refused rows alternate.
    """
    stored = _stored_records(_stored_json(seed_payloads() + _rich_payloads(), authority=operation))
    before_a_window = (TRANSITIONAL_WINDOWS["RATE_5"][0] - timedelta(days=1)).isoformat()
    after_a_window = (TRANSITIONAL_WINDOWS["RATE_2"][1] + timedelta(days=1)).isoformat()
    records: dict[str, dict[str, object]] = {}
    for position, (invoice_id, record) in enumerate(stored.items()):
        records[invoice_id] = record
        for offset, change in enumerate(
            ({"iva_category": "not_a_registry_category"}, {"issued_at": before_a_window}, {"issued_at": after_a_window})
        ):
            altered_id = f"{position * 3 + offset:064x}"
            records[altered_id] = {**record, **change, "invoice_id": altered_id}
    catalogue = decode_authenticated_invoice_catalogue(records, authority=operation)

    together = catalogue.values_or_refused(authority=operation)

    assert tuple(together) == tuple(records)
    shared = GovernedValidationMemo(operation)
    for invoice_id, read in together.items():
        verdicts: list[Invoice | str] = []
        for memo in (_Forgetful(operation), shared):
            try:
                verdicts.append(
                    load_invoice(records[invoice_id], authority=operation, memo=memo, authenticated_stored_read=True)
                )
            except (InvoiceValidationError, ValidationError) as refusal:
                verdicts.append(str(refusal))
        afresh, remembered = verdicts
        assert remembered == afresh
        assert read == (afresh if isinstance(afresh, Invoice) else None)
    refused = sum(read is None for read in together.values())
    assert len(stored) <= refused < len(records) - len(stored)


def test_a_line_naming_a_rate_the_registry_does_not_declare_refuses_its_invoice_and_no_other(
    operation: GovernedFactSource,
) -> None:
    records = _stored_records(_stored_json(_rich_payloads(), authority=operation))
    broken, *others = records
    lines = TypeAdapter(list[dict[str, object]]).validate_python(records[broken]["lines"])
    records[broken]["lines"] = [{**lines[0], "iva_rate": "RATE_SINCE_WITHDRAWN"}, *lines[1:]]
    catalogue = decode_authenticated_invoice_catalogue(records, authority=operation)

    read = catalogue.values_or_refused(authority=operation)

    assert read[broken] is None
    assert others
    assert all(read[invoice_id] is not None for invoice_id in others)
    with pytest.raises(InvoiceValidationError) as refusal:
        catalogue.require(broken, authority=operation)
    assert refusal.value.context == {"invoice_id": broken, "field": "iva_rate"}


@pytest.mark.parametrize("kind", [None, *InvoiceKind])
def test_a_refused_record_is_answered_as_refused_and_another_kind_is_passed_over(
    kind: InvoiceKind | None, operation: GovernedFactSource
) -> None:
    records = _stored_records(_stored_json(_rich_payloads(), authority=operation))
    wanted = [key for key, record in records.items() if kind is None or record["kind"] == kind.value]
    records[wanted[0]]["base_total"] = "not an amount"

    read = decode_authenticated_invoice_catalogue(records, authority=operation).values_or_refused(
        kind=kind, authority=operation
    )

    assert list(read) == wanted
    assert [key for key, invoice in read.items() if invoice is None] == wanted[:1]


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("base_total", "-1.00", "invoice totals must be non-negative"),
        ("kind", "sideways", "kind must be an InvoiceKind"),
        ("payment_status", "MAYBE", "payment_status must be a PaymentStatus"),
        ("issued_at", "not-a-date", "is not a valid ISO-8601 date"),
        ("lines", [], "invoice must carry at least one line"),
        ("invoice_id", "not-hex", "invoice_id"),
        ("unexpected_field", "x", "Extra inputs are not permitted"),
    ],
)
def test_structural_refusals_still_fire_on_an_authenticated_read(
    field: str, value: object, expected: str, operation: GovernedFactSource
) -> None:
    """Types, enum membership and field constraints are unaffected by the skipped re-derivation."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    record[field] = value

    assert expected in _refusal_of(invoice_id, record, authority=operation)


def test_a_missing_required_field_and_a_missing_id_are_refused(operation: GovernedFactSource) -> None:
    """A record the store returns incomplete is refused rather than completed by derivation."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    without_name = {key: value for key, value in record.items() if key != "counterparty_name"}
    assert "counterparty_name" in _refusal_of(invoice_id, without_name, authority=operation)

    without_id = {key: value for key, value in record.items() if key != "invoice_id"}
    assert "invoice_id" in _refusal_of(invoice_id, without_id, authority=operation)


def test_a_record_keyed_by_another_id_is_refused(operation: GovernedFactSource) -> None:
    """The catalogue key must be the invoice's own id."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    wrong_key = "0" * 64

    with pytest.raises(InvoiceValidationError, match=f"does not match invoice_id '{invoice_id}'"):
        decode_authenticated_invoice_catalogue({wrong_key: record}, authority=operation).require(
            wrong_key, authority=operation
        )


def test_a_read_validates_only_the_invoices_it_returns(operation: GovernedFactSource) -> None:
    """One malformed record refuses a read that returns it and no read that does not."""
    stored = _stored_records(
        _stored_json(
            [
                seed_payload(SeedCase(1, date(2025, 7, 7), ("RATE_21",))),
                seed_payload(SeedCase(2, date(2025, 7, 7), ("RATE_21",), kind="received")),
            ],
            authority=operation,
        )
    )
    (issued_id, issued), (received_id, received) = stored.items()
    received["lines"] = []
    catalogue = decode_authenticated_invoice_catalogue(
        {issued_id: issued, received_id: received},
        authority=operation,
    )

    assert catalogue.require(issued_id, authority=operation).invoice_id == issued_id
    assert [invoice.invoice_id for invoice in catalogue.values(kind=InvoiceKind.ISSUED, authority=operation)] == [
        issued_id
    ]
    with pytest.raises(InvoiceValidationError, match="invoice must carry at least one line"):
        catalogue.require(received_id, authority=operation)
    with pytest.raises(InvoiceValidationError, match="invoice must carry at least one line"):
        catalogue.values(authority=operation)
    with pytest.raises(InvoiceValidationError, match="invoice must carry at least one line"):
        catalogue.values(kind=InvoiceKind.RECEIVED, authority=operation)
    assert catalogue.get("f" * 64, authority=operation) is None


def test_a_malformed_kind_refuses_a_filtered_list_instead_of_dropping_out(operation: GovernedFactSource) -> None:
    """Only a record of another valid kind is passed over unvalidated."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    record["kind"] = "ISSUED"
    catalogue = decode_authenticated_invoice_catalogue({invoice_id: record}, authority=operation)

    with pytest.raises(InvoiceValidationError, match="kind must be an InvoiceKind"):
        catalogue.values(kind=InvoiceKind.RECEIVED, authority=operation)


def test_attributed_buckets_are_read_from_every_record_without_validation(operation: GovernedFactSource) -> None:
    """The ownership guard sees a record no read returns, and refuses a non-text bucket id."""
    invoice_id, record = _one_stored_record(SeedCase(1, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    other_id, other = _one_stored_record(SeedCase(2, date(2025, 7, 7), ("RATE_21",)), authority=operation)
    record["bucket_id"] = f"  {_BUCKET} "
    other["lines"] = []
    catalogue = decode_authenticated_invoice_catalogue(
        {invoice_id: record, other_id: other},
        authority=operation,
    )
    assert catalogue.attributed_bucket_ids() == frozenset({_BUCKET})

    other["bucket_id"] = 7
    with pytest.raises(InvoiceValidationError, match="bucket_id must be a string"):
        decode_authenticated_invoice_catalogue({other_id: other}, authority=operation).attributed_bucket_ids()


def test_lifecycle_stamps_keep_their_utc_typing(operation: GovernedFactSource) -> None:
    """A naive stamp is refused; an aware one reads back as the same instant."""
    invoice_id, record = _one_stored_record(
        SeedCase(1, date(2025, 7, 7), ("RATE_21",), extra={"created_at": "2025-07-07T10:00:00+00:00"}),
        authority=operation,
    )
    assert decode_authenticated_invoice_catalogue({invoice_id: record}, authority=operation).require(
        invoice_id, authority=operation
    ).created_at == datetime(2025, 7, 7, 10, tzinfo=UTC)
    record["created_at"] = "2025-07-07T10:00:00"
    assert "created_at" in _refusal_of(invoice_id, record, authority=operation)
