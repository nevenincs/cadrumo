"""The invoice totals add the documents of the dates asked, say what they left out, and write nothing.

Every expected amount is worked out by hand beside the figures it comes from.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository, invoice_object_key
from ....adapters.persistence.storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from ....adapters.persistence.storage.sql.tables import secure_objects_table
from ....adapters.persistence.storage.tests.secure_sql import (
    TestRuntimeProfile,
    isolated_runtime_profile,
    mutate_encrypted_secure_object_json,
)
from ....application.invoices.totals_operation import (
    LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
    LedgerInvoiceTotalsExecutionResult,
    LedgerInvoiceTotalsExecutor,
    LedgerInvoiceTotalsRequest,
    LedgerInvoiceTotalsResult,
)
from ....application.operations.models import OperationRequest
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.external_constants import OutputLanguage
from ....core.operations import profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_boundary import authority_context
from ....domain.calculations.registry.invoice_legal_classification import (
    resolve_invoice_legal_classification_catalogue,
)
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice, InvoiceLine, validate_invoice
from ....domain.iva.schema import InvoiceKind
from ...invoice_inspection_composition import build_invoice_inspection_read_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "d0c5d0c5-0000-4000-8000-0000000000d2"
_YEAR = filing_year_envelope().horizon
_FIRST, _LAST = date(_YEAR, 7, 1), date(_YEAR, 9, 30)
_INSIDE = date(_YEAR, 8, 10)
_NO_CORRECTION = "none"


@pytest.fixture
def profile(tmp_path: Path) -> Generator[TestRuntimeProfile]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as active:
        yield active


class _Store:
    """The profile's real encrypted invoice store, written through its own repository."""

    def __init__(self, profile: TestRuntimeProfile, operation: PinnedAuthorityOperation) -> None:
        self.profile = profile
        self.operation = operation
        self.repository = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)

    def save(self, *invoices: Invoice) -> None:
        catalogue = InvoiceCatalogue.model_validate(list(invoices), context=authority_context(self.operation))
        self.repository.save(catalogue, operation=self.operation)
        self.repository.adopt_stored_layout(operation=self.operation)

    def rewrite_stored_field(self, invoice: Invoice, field: str, value: object) -> None:
        """Rewrite one field in the invoice's encrypted row, and nothing else of it."""

        def mutate(envelope: dict[str, Any]) -> None:
            record = envelope["payload"]
            assert field in record
            record[field] = value

        mutate_encrypted_secure_object_json(
            self.profile.repository._engine,
            row_statement=select(secure_objects_table).where(
                secure_objects_table.c.namespace == INVOICE_CATALOGUE_NAMESPACE.namespace,
                secure_objects_table.c.object_key == invoice_object_key(invoice.invoice_id),
            ),
            mutate=mutate,
        )

    def invoice(
        self,
        number: str,
        *,
        base: str = "100.00",
        iva: str = "21.00",
        issued: date = _INSIDE,
        kind: InvoiceKind = InvoiceKind.ISSUED,
        method: str = _NO_CORRECTION,
        increases: bool = False,
        **facts: object,
    ) -> Invoice:
        """Return one validated invoice of a single 21 % line, or the correction ``method`` names."""
        base_total, iva_total = Decimal(base), Decimal(iva)
        extra = sum((Decimal(str(facts.get(name, "0"))) for name in ("recargo_amount", "suplido_amount")), Decimal(0))
        payload: dict[str, object] = {
            "bucket_id": _BUCKET,
            "kind": kind,
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "invoice_number": number,
            "issued_at": issued,
            "counterparty_name": "Cliente SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": base_total,
            "iva_total": iva_total,
            "grand_total": base_total + iva_total + extra,
            "currency": "EUR",
            "lines": (
                InvoiceLine(
                    description="Servicio",
                    quantity=Decimal(1),
                    unit_price=base_total,
                    subtotal=base_total,
                    iva_rate=IvaRate.from_registry("RATE_21"),
                    iva_amount=iva_total,
                ),
            ),
            "payment_status": PaymentStatus.PENDING,
        }
        if method != _NO_CORRECTION:
            words = resolve_invoice_legal_classification_catalogue(effective_date=issued, authority=self.operation)
            payload |= {
                "invoice_class": InvoiceClass.from_registry("RECTIFICATIVA"),
                "series": "R",
                "rectification_method": str(
                    words.diferencia_token if method == "difference" else words.sustitucion_token
                ),
                "rectification_cause": str(words.otra_modificacion_cause_token),
                "rectification_direction": str(words.aumento_token if increases else words.minoracion_token),
            }
        invoice = Invoice.model_validate(payload | facts, context=authority_context(self.operation))
        return validate_invoice(invoice, authority=self.operation, write_admission=True)

    def dollars(
        self,
        number: str,
        *,
        rate: str | None,
        base: str = "100.00",
        iva: str = "21.00",
        method: str = _NO_CORRECTION,
        rectifies: str | None = None,
    ) -> Invoice:
        """Return one invoice in dollars, with the euros per dollar stored on it, or none."""
        return self.invoice(
            number,
            base=base,
            iva=iva,
            method=method,
            currency="USD",
            rectifies_invoice_number=rectifies,
            fx_rate=None if rate is None else Decimal(rate),
            fx_rate_date=None if rate is None else _INSIDE,
            fx_rate_source=None if rate is None else "ECB",
        )

    def ask(self, **facts: object) -> LedgerInvoiceTotalsResult:
        operands = RecordingOperands("0" * 64)
        asked = {"profile_id": UUID(_BUCKET), "kind": InvoiceKind.ISSUED, "issued_from": _FIRST, "issued_to": _LAST}
        request = OperationRequest[LedgerInvoiceTotalsRequest](
            definition_id=LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(_BUCKET),
            payload=LedgerInvoiceTotalsRequest.model_validate(asked | facts),
        )
        context = executor_context(
            LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
            profile_id=_BUCKET,
            operation=self.operation,
            cancellation=IrreversibleSectionGrant(),
            events=RecordingEvents(),
            operands=operands,
        )
        asyncio.run(LedgerInvoiceTotalsExecutor(build_invoice_inspection_read_ports).execute(request, context))
        (stored,) = operands.stored
        assert isinstance(stored, LedgerInvoiceTotalsExecutionResult)
        return stored.result


@pytest.fixture
def store(profile: TestRuntimeProfile, operation: PinnedAuthorityOperation) -> _Store:
    return _Store(profile, operation)


def _amounts(answer: LedgerInvoiceTotalsResult) -> tuple[Decimal, ...]:
    parts = (answer.base_eur, answer.iva_eur, answer.recargo_eur, answer.suplido_eur, answer.total_eur)
    return tuple(Decimal(part.decimal) for part in parts)


def _decimals(*amounts: str) -> tuple[Decimal, ...]:
    return tuple(Decimal(amount) for amount in amounts)


def test_the_invoices_of_the_dates_add_up_with_both_ends_included_and_one_kind_only(store: _Store) -> None:
    store.save(
        store.invoice("F-1", base="100.00", iva="21.00", issued=_FIRST),
        store.invoice("F-2", base="200.00", iva="42.00", issued=_LAST),
        store.invoice("F-3", base="50.00", iva="10.50", recargo_amount=Decimal("2.60"), suplido_amount=Decimal("7.00")),
        store.invoice("F-0", base="999.00", iva="209.79", issued=_FIRST - timedelta(days=1)),
        store.invoice("F-4", base="999.00", iva="209.79", issued=_LAST + timedelta(days=1)),
        store.invoice("C-1", base="30.00", iva="6.30", kind=InvoiceKind.RECEIVED),
    )

    issued, received = store.ask(), store.ask(kind=InvoiceKind.RECEIVED)

    # 100 + 200 + 50; 21 + 42 + 10.50; and 350 + 73.50 + 2.60 + 7 = 433.10.
    assert _amounts(issued) == _decimals("350.00", "73.50", "2.60", "7.00", "433.10")
    assert (issued.count, issued.included_count, issued.complete) == (3, 3, True)
    assert (issued.kind, issued.issued_from, issued.issued_to) == (InvoiceKind.ISSUED, _FIRST, _LAST)
    assert (issued.date_basis, issued.currencies) == ("issued_at", ("EUR",))
    assert _amounts(received) == _decimals("30.00", "6.30", "0", "0", "36.30")
    assert received.count == 1


def test_a_foreign_invoice_counts_at_its_stored_rate_and_is_left_out_without_one(store: _Store) -> None:
    store.save(
        store.invoice("F-1"),
        store.dollars("F-2", rate="0.9", base="200.00", iva="42.00"),
        store.dollars("F-3", rate=None, base="5000.00", iva="1050.00"),
    )

    answer = store.ask()

    # 100 + 200 x 0.9 = 280; 21 + 42 x 0.9 = 58.80. The 5,000 dollars are in no figure.
    assert _amounts(answer) == _decimals("280.00", "58.80", "0", "0", "338.80")
    assert (answer.count, answer.included_count, answer.converted_count, answer.unconverted_count) == (3, 2, 1, 1)
    assert answer.complete is False
    assert answer.currencies == ("EUR", "USD")


def test_corrections_count_as_the_change_they_make(store: _Store) -> None:
    store.save(
        store.invoice("F-1", base="1000.00", iva="210.00", issued=_FIRST - timedelta(days=40)),
        store.invoice("F-2", base="500.00", iva="105.00"),
        store.invoice("R-1", base="80.00", iva="16.80", method="difference", rectifies_invoice_number="F-2"),
        store.invoice("R-2", base="700.00", iva="147.00", method="substitution", rectifies_invoice_number="F-1"),
        store.invoice(
            "R-3", base="10.00", iva="2.10", method="difference", increases=True, rectifies_invoice_number="F-2"
        ),
    )

    answer = store.ask()

    # F-2 500, less 80, less the 300 by which R-2 replaces F-1's 1,000, plus 10: 130.
    # The IVA the same way: 105 - 16.80 - 63 + 2.10 = 27.30.
    assert _amounts(answer) == _decimals("130.00", "27.30", "0", "0", "157.30")
    assert (answer.count, answer.rectifying_count, answer.rectifying_unresolved_count) == (4, 3, 0)
    assert answer.complete is True


def test_a_correction_in_another_currency_is_converted_at_its_own_rate(store: _Store) -> None:
    store.save(store.dollars("R-1", rate="0.5", base="80.00", iva="16.80", method="difference", rectifies="F-9"))

    answer = store.ask()

    # -80 x 0.5 and -16.80 x 0.5: a period of corrections alone is below zero.
    assert _amounts(answer) == _decimals("-40.00", "-8.40", "0", "0", "-48.40")
    assert (answer.converted_count, answer.complete) == (1, True)


def test_the_total_of_a_foreign_invoice_is_the_one_the_invoice_itself_states_in_euros(store: _Store) -> None:
    invoice = store.dollars("F-1", rate="0.5", base="0.01", iva="0.00", method=_NO_CORRECTION)
    with_extras = store.invoice(
        "F-2",
        base="100.01",
        iva="21.01",
        currency="USD",
        fx_rate=Decimal("0.5"),
        fx_rate_date=_INSIDE,
        fx_rate_source="ECB",
    )
    correction = store.dollars("R-1", rate="0.5", base="50.01", iva="10.51", method="difference", rectifies="F-2")
    store.save(invoice, with_extras)

    whole = store.ask()
    store.save(correction)
    change = store.ask()

    # 0.01 x 0.5 rounds to 0.01. 100.01 and 21.01 at 0.5 round to 50.01 and 10.51, which add to
    # 60.52, while the 121.02 dollars the invoice comes to are 60.51 euros.
    assert _amounts(whole) == _decimals("50.02", "10.51", "0", "0", "60.52")
    assert Decimal(whole.total_eur.decimal) == (invoice.grand_total_eur or 0) + (with_extras.grand_total_eur or 0)
    # 50.01 and 10.51 at 0.5 round to 25.01 and 5.26, which add to 30.27; the 60.52 dollars are 30.26.
    assert _amounts(change) == _decimals("-25.01", "-5.26", "0", "0", "-30.26")


def test_a_correction_whose_change_is_unknown_is_left_out_and_counted(store: _Store) -> None:
    store.save(
        store.invoice("F-1"),
        store.invoice("R-1", base="700.00", iva="147.00", method="substitution", rectifies_invoice_number="GONE"),
        store.invoice(
            "R-2",
            base="80.00",
            iva="16.80",
            method="difference",
            rectifies_invoice_number="F-1",
            suplido_amount=Decimal("5.00"),
        ),
    )

    answer = store.ask()

    assert _amounts(answer) == _decimals("100.00", "21.00", "0", "0", "121.00")
    assert (answer.count, answer.included_count) == (3, 1)
    assert (answer.rectifying_count, answer.rectifying_unresolved_count, answer.complete) == (2, 2, False)


@pytest.mark.parametrize(
    ("field", "stored"),
    [("base_total", "not an amount"), ("base_total", "100.01"), ("iva_category", "category_since_withdrawn")],
)
def test_a_stored_invoice_full_validation_refuses_is_counted_and_left_out(
    store: _Store, field: str, stored: str
) -> None:
    broken = store.invoice("F-2")
    store.save(store.invoice("F-1"), broken)
    store.rewrite_stored_field(broken, field, stored)
    with pytest.raises(InvoiceValidationError):
        store.repository.load_authenticated_by_ids([broken.invoice_id], operation=store.operation).require(
            broken.invoice_id, authority=store.operation
        )

    answer = store.ask()

    assert _amounts(answer) == _decimals("100.00", "21.00", "0", "0", "121.00")
    assert (answer.count, answer.included_count, answer.unreadable_count, answer.complete) == (2, 1, 1, False)


@pytest.mark.parametrize("field", ["counterparty_tax_id", "collected_on_behalf_of_tax_id"])
@pytest.mark.parametrize("stored", [15016, ["B00015016"], {"value": "B00015016"}], ids=["number", "list", "object"])
def test_a_stored_invoice_whose_tax_identifier_is_not_text_is_counted_and_left_out(
    store: _Store, field: str, stored: object
) -> None:
    broken = store.invoice("F-2", base="300.00", iva="63.00")
    received = store.invoice("C-1", base="30.00", iva="6.30", kind=InvoiceKind.RECEIVED)
    store.save(store.invoice("F-1"), broken, received)
    store.rewrite_stored_field(broken, field, stored)

    issued, other_kind = store.ask(), store.ask(kind=InvoiceKind.RECEIVED)

    assert _amounts(issued) == _decimals("100.00", "21.00", "0", "0", "121.00")
    assert (issued.count, issued.included_count, issued.unreadable_count, issued.complete) == (2, 1, 1, False)
    assert (other_kind.count, other_kind.unreadable_count, other_kind.complete) == (1, 0, True)


def test_an_invoice_that_accrues_outside_the_dates_is_in_the_total_and_counted(store: _Store) -> None:
    words = resolve_invoice_legal_classification_catalogue(effective_date=_INSIDE, authority=store.operation)
    before = _FIRST - timedelta(days=1)
    store.save(
        store.invoice("F-1"),
        store.invoice(
            "F-2",
            issued=_FIRST,
            operation_date=before,
            operation_date_role=str(words.operation_performed_token),
        ),
    )

    answer = store.ask()

    assert (answer.count, answer.included_count, answer.accrued_outside_dates_count) == (2, 2, 1)
    assert answer.complete is True


def test_no_invoice_in_the_dates_is_a_complete_zero(store: _Store) -> None:
    store.save(store.invoice("F-1", issued=_FIRST - timedelta(days=1)))

    answer = store.ask()

    assert _amounts(answer) == _decimals("0", "0", "0", "0", "0")
    assert (answer.count, answer.complete, answer.currencies) == (0, True, ())


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_the_reply_says_itself_what_it_left_out_and_that_it_is_no_modelo_figure(
    store: _Store, language: OutputLanguage
) -> None:
    store.save(
        store.invoice("F-1"),
        store.dollars("F-2", rate=None),
        store.dollars("F-3", rate=None),
        store.invoice("R-1", method="substitution", rectifies_invoice_number="GONE"),
    )

    partial = store.ask(output_language=language)
    whole = store.ask(output_language=language, kind=InvoiceKind.RECEIVED)

    assert partial.words_language is language
    assert "Modelo 303" in partial.basis_note
    assert ": 2." in partial.left_out
    assert ": 1." in partial.left_out
    assert ": 0" not in partial.left_out
    assert ": 0." in partial.accrual_note
    assert whole.left_out != partial.left_out
    assert not any(character.isdigit() for character in whole.left_out)
    words = (partial.basis_note, partial.accrual_note, partial.left_out, whole.left_out)
    assert not any("application.invoices" in text or "{" in text for text in words)


@pytest.mark.parametrize("missing", ["kind", "issued_from", "issued_to"])
def test_a_call_without_a_kind_or_without_both_dates_is_refused(missing: str) -> None:
    asked = {"profile_id": UUID(_BUCKET), "kind": InvoiceKind.ISSUED, "issued_from": _FIRST, "issued_to": _LAST}
    assert LedgerInvoiceTotalsRequest.model_validate(asked)
    del asked[missing]

    with pytest.raises(ValidationError, match="Field required"):
        LedgerInvoiceTotalsRequest.model_validate(asked)


def test_dates_that_run_backwards_are_refused_and_a_single_day_is_not(store: _Store) -> None:
    store.save(store.invoice("F-1"))

    assert store.ask(issued_from=_INSIDE, issued_to=_INSIDE).count == 1
    with pytest.raises(ValidationError, match="issued_to must not precede issued_from"):
        store.ask(issued_from=_LAST, issued_to=_FIRST)


def test_the_read_leaves_every_stored_object_as_it_was(store: _Store) -> None:
    store.save(store.invoice("F-1"), store.invoice("F-2"))

    def stored() -> list[tuple[object, ...]]:
        with store.profile.repository.guarded_session_scope() as session:
            return [tuple(row) for row in session.execute(select(secure_objects_table))]

    before = stored()
    store.ask()

    assert before
    assert stored() == before
