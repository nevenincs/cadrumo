"""The Modelo 130 expense box names the movements that hold it, and a foreign payment outside IVA counts in euros.

Under devengo (RIRPF art. 7.1) an expense with no document stating when it
accrued is placed in no ejercicio, so box 02 stays unresolved rather than
reading a guessed figure. The box's note counts those movements and keeps their
ids, and each movement gets a note of its own that says why and leads to it.

A foreign-currency payment outside the IVA taxable event has no base imponible
for LIVA art. 79.Once to convert; the gasto is the payment, read at the euro
value its stored rate gives, and the ledger preflight asks for no euro base.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytest

from ....core.config import override_settings
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import clear_output_language_cache, tr
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.iva_category_catalogue import registry_category_projection
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.categories.spending_category import SpendingCategory
from ....domain.currency.models import EurRateLookup, EurRateLookupStatus
from ....domain.currency.service import ECB_RATE_SOURCE_ID, CurrencyNormalizationService
from ....domain.invoices.tests.catalogue_support import build_invoice_catalogue
from ....domain.iva.schema import IvaCategory
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.user_profile.tests.imputation_criterion_facts import cash_criterion_facts
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...actividad_asset.history import ActivityAssetHistory
from ...ledger.actions_manual import transaction_from_command
from ...ledger.models import ManualLedgerTransactionCommand
from ...ledger.preflight import HeldTransactionCatalogue, LedgerPreflightIssueReason, preflight_transaction_catalogue
from ...modelo.projection_words import unresolved_binding_words
from ...modelo.work_profile import ModeloWorkProfile
from ..source_mesh import CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryInvoiceCatalogueRepository,
    cash_criterion_profile,
    resolve_m100,
    resolve_m130,
)
from .test_renta_imputation_criterion import received

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_EXPENSES_BINDING = "modelo-130-actividad-economica-gastos-cumulative"
_CRITERION_PATH = "irpf.activity_income_imputation_criterion"
_RATE = Decimal("0.8765")


class _FixedRate:
    rate_source_id = ECB_RATE_SOURCE_ID

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        del currency
        return EurRateLookup(
            status=EurRateLookupStatus.FOUND,
            rate_date=rate_date,
            source=self.rate_source_id,
            rate=_RATE,
            observation_date=rate_date,
        )


def _expense(
    year: int,
    name: str,
    amount: Decimal,
    currency: str,
    *,
    taxable_base: Decimal | None = None,
    iva_rate: Decimal | None = None,
    iva_amount: Decimal | None = None,
    accrual_date: date | None = None,
    iva_category: IvaCategory | None = None,
    operation: PinnedAuthorityOperation,
) -> Transaction:
    paid = date(year, 2, 12)
    command = ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=paid,
        value_date=paid,
        amount=amount,
        currency=currency,
        direction=TransactionDirection.OUTGOING,
        counterparty="Proveedor",
        description=name,
        business_classification=BusinessClassification.BUSINESS,
        category_id=SpendingCategory.from_registry("software_suscripcion").value,
        source_jurisdiction="ES",
        actor="operator",
        source_command="aeat app ledger add",
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
        accrual_date=accrual_date,
        iva_category=iva_category,
    )
    return transaction_from_command(
        command,
        occurred_at=datetime(year, 2, 13, 9, tzinfo=UTC),
        currency_normalizer=CurrencyNormalizationService(rate_provider=_FixedRate()),
        operation=operation,
    )


def _accrual_profile(year: int) -> ModeloWorkProfile:
    """A complete profile that declares devengo for ``year``, the criterion RIRPF art. 7.1 sets by default."""
    operation = governed_facts_in_scope()
    assert isinstance(operation, PinnedAuthorityOperation)
    facts = tuple(
        UserProfileFact.model_validate({**fact.model_dump(), "value": "devengo"})
        if fact.path == _CRITERION_PATH
        else fact
        for fact in cash_criterion_facts(year)
    )
    assert any(fact.path == _CRITERION_PATH for fact in facts)
    return ModeloWorkProfile(
        record=create_user_profile_record(
            setup_state=ProfileSetupState.COMPLETE,
            profile_id=BUCKET_ID,
            facts=(UserProfileFact(path="identity.tax_id", value="X0001500M"), *facts),
            context=operation.profile_create_context(),
        ),
        profile_decode_context=operation.profile_decode_context(),
    )


def _outside_iva_scope(year: int, *, operation: PinnedAuthorityOperation) -> IvaCategory:
    outside = registry_category_projection(
        "received_outside_iva_scope", effective_date=date(year, 2, 12), authority=operation
    )
    assert outside, "the registry names no category outside the IVA taxable event"
    return IvaCategory(sorted(outside)[0])


@pytest.mark.parametrize("year", tuple(filing_year_envelope().years))
def test_an_expense_box_held_by_unplaced_movements_names_each_movement_and_why(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    rows = (
        _expense(year, "licencia", Decimal("50.00"), "USD", operation=authority_operation),
        _expense(
            year,
            "hosting",
            Decimal("121.00"),
            "EUR",
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("21.00"),
            operation=authority_operation,
        ),
    )

    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        clear_output_language_cache()
        try:
            resolution = resolve_m130(
                ActivityAssetHistory(),
                "1T",
                rows=rows,
                year=year,
                profile=_accrual_profile(year),
                operation=authority_operation,
            )
        finally:
            clear_output_language_cache()

    box_notes = [
        diagnostic
        for diagnostic in resolution.diagnostics
        if diagnostic.reason == "unresolved_binding" and diagnostic.binding_id == _EXPENSES_BINDING
    ]
    assert len(box_notes) == 1
    fact = box_notes[0].fact
    assert fact is not None
    assert fact.sentence is CalculationNoteSentence.LEDGER_ROWS_UNPLACED_NAMED
    assert set(fact.row_refs) == {row.transaction_id for row in rows}
    assert dict(fact.values)["count"] == "2"
    words = unresolved_binding_words(fact, language=OutputLanguage.ES)
    assert words != unresolved_binding_words(None, language=OutputLanguage.ES)
    assert "2" in words
    # The box names one of the movements it waits on as the Libro shows it, in its own currency.
    named = next(row for row in rows if f"«{row.raw.description}»" in words)
    assert named.raw.currency in words or "€" in words
    assert f"{named.raw.booked_date.day} " in words

    movement_notes = {
        diagnostic.source_ref: diagnostic
        for diagnostic in resolution.diagnostics
        if diagnostic.reason == "source_domain_not_ready"
        and diagnostic.source_ref is not None
        and diagnostic.source_ref.startswith("transaction:")
    }
    assert set(movement_notes) == {f"transaction:{row.transaction_id}" for row in rows}
    cause = tr("aggregation.renta_gasto_ledger.unplaced.accrual_unknown", locale=OutputLanguage.ES.value)
    for note in movement_notes.values():
        assert note.message_language is OutputLanguage.ES
        assert note.message == cause
        assert "accrual_unknown" not in note.message


@pytest.mark.parametrize("year", tuple(filing_year_envelope().years))
def test_a_stated_accrual_date_places_the_movement_and_the_box_resolves(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    row = _expense(
        year,
        "hosting",
        Decimal("121.00"),
        "EUR",
        taxable_base=Decimal("100.00"),
        iva_rate=Decimal("0.21"),
        iva_amount=Decimal("21.00"),
        accrual_date=date(year, 2, 1),
        operation=authority_operation,
    )

    resolution = resolve_m130(
        ActivityAssetHistory(),
        "1T",
        rows=(row,),
        year=year,
        profile=_accrual_profile(year),
        operation=authority_operation,
    )

    assert resolution.binding_values[_EXPENSES_BINDING] == Decimal("100.00")
    assert not [d for d in resolution.diagnostics if d.source_ref == f"transaction:{row.transaction_id}"]


@pytest.mark.parametrize("year", tuple(filing_year_envelope().years))
def test_a_foreign_payment_outside_iva_counts_at_its_euro_value_and_preflight_asks_no_euro_base(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    amount = Decimal("80.00")
    row = _expense(year, "cuota extranjera", amount, "USD", operation=operation)
    row = Transaction.model_validate(row.model_dump() | {"iva_category": _outside_iva_scope(year, operation=operation)})
    expected = (amount * _RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    resolution = resolve_m130(
        ActivityAssetHistory(), "1T", rows=(row,), year=year, profile=cash_criterion_profile(year), operation=operation
    )

    assert resolution.binding_values[_EXPENSES_BINDING] == expected
    assert not [d for d in resolution.diagnostics if d.source_ref == f"transaction:{row.transaction_id}"]

    report = preflight_transaction_catalogue(
        bucket_id=BUCKET_ID,
        period=Period.from_year_and_code(year, "1T"),
        transactions=TransactionCatalogue.from_transactions((row,), authority=operation),
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((row,), authority=operation)),
        cash_accounting_enrolled=False,
        operation=operation,
    )
    assert LedgerPreflightIssueReason.MISSING_EUR_TAX_SUBSTRATE not in {issue.reason for issue in report.issues}


@pytest.mark.parametrize("year", tuple(filing_year_envelope().years))
def test_the_annual_expense_boxes_name_the_unplaced_movements_too(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    rows = (
        _expense(year, "licencia", Decimal("50.00"), "USD", operation=authority_operation),
        _expense(
            year,
            "hosting",
            Decimal("121.00"),
            "EUR",
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("21.00"),
            operation=authority_operation,
        ),
    )

    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        clear_output_language_cache()
        try:
            resolution = resolve_m100(
                ActivityAssetHistory(),
                rows=rows,
                year=year,
                profile=_accrual_profile(year),
                operation=authority_operation,
            )
        finally:
            clear_output_language_cache()

    box_notes = [diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unresolved_binding"]
    assert box_notes
    for note in box_notes:
        assert note.fact is not None
        assert note.fact.sentence is CalculationNoteSentence.LEDGER_ROWS_UNPLACED_NAMED
        assert set(note.fact.row_refs) == {row.transaction_id for row in rows}
        assert any(
            f"«{row.raw.description}»" in unresolved_binding_words(note.fact, language=OutputLanguage.ES)
            for row in rows
        )
        assert dict(note.fact.values)["count"] == "2"

    cause = tr("aggregation.renta_gasto_ledger.unplaced.accrual_unknown", locale=OutputLanguage.ES.value)
    movement_notes = {
        diagnostic.source_ref: diagnostic.message
        for diagnostic in resolution.diagnostics
        if diagnostic.reason == "source_domain_not_ready"
        and diagnostic.source_ref is not None
        and diagnostic.source_ref.startswith("transaction:")
    }
    assert movement_notes == {f"transaction:{row.transaction_id}": cause for row in rows}


def _reporter_ledger(year: int, *, operation: PinnedAuthorityOperation) -> tuple[Transaction, ...]:
    """Every movement dated for accrual: euro purchases, USD reverse-charge services and USD payments outside IVA."""
    accrued = date(year, 2, 12)
    reverse_charge = IvaCategory("intra_community_service_acquisition_reverse_charge")
    return (
        *(
            _expense(
                year,
                f"compra {index}",
                Decimal("121.00"),
                "EUR",
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
                accrual_date=accrued,
                operation=operation,
            )
            for index in range(3)
        ),
        *(
            _expense(
                year,
                f"servicio {index}",
                Decimal("50.00"),
                "USD",
                taxable_base=Decimal("50.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("10.50"),
                accrual_date=accrued,
                iva_category=reverse_charge,
                operation=operation,
            )
            for index in range(4)
        ),
        *(
            Transaction.model_validate(
                _expense(
                    year, f"cuota {index}", Decimal("30.00"), "USD", accrual_date=accrued, operation=operation
                ).model_dump()
                | {"iva_category": _outside_iva_scope(year, operation=operation)}
            )
            for index in range(3)
        ),
    )


def _resolve_in_spanish(
    rows: tuple[Transaction, ...],
    year: int,
    invoices: InMemoryInvoiceCatalogueRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> CalculationSourceResolution:
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        clear_output_language_cache()
        try:
            return resolve_m130(
                ActivityAssetHistory(),
                "1T",
                rows=rows,
                year=year,
                profile=_accrual_profile(year),
                invoices=invoices,
                operation=operation,
            )
        finally:
            clear_output_language_cache()


@pytest.mark.parametrize("year", tuple(filing_year_envelope().years))
def test_a_received_invoice_no_movement_names_is_what_holds_a_fully_dated_expense_box(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    unpaid = received(date(year, 2, 1), linked=())
    invoices = InMemoryInvoiceCatalogueRepository()
    invoices.save(build_invoice_catalogue((unpaid,)), operation=authority_operation)
    rows = _reporter_ledger(year, operation=authority_operation)

    resolution = _resolve_in_spanish(rows, year, invoices, operation=authority_operation)

    # Every dated movement is placed, the USD ones at their stamped rate; none has a note of its own.
    assert not [d for d in resolution.diagnostics if (d.source_ref or "").startswith("transaction:")]
    (box_note,) = [
        d for d in resolution.diagnostics if d.reason == "unresolved_binding" and d.binding_id == _EXPENSES_BINDING
    ]
    assert box_note.fact is not None
    assert box_note.fact.sentence is CalculationNoteSentence.RECEIVED_INVOICES_UNCLASSIFIED
    assert box_note.fact.row_refs == (unpaid.invoice_id,)
    assert dict(box_note.fact.values)["count"] == "1"
    assert unresolved_binding_words(box_note.fact, language=OutputLanguage.ES) != unresolved_binding_words(
        None, language=OutputLanguage.ES
    )

    (invoice_note,) = [d for d in resolution.diagnostics if d.source_ref == f"invoice:{unpaid.invoice_id}"]
    assert invoice_note.reason == "source_domain_not_ready"
    assert invoice_note.message_language is OutputLanguage.ES
    assert invoice_note.message == tr(
        "aggregation.renta_gasto_ledger.unclassified_invoice.no_movement",
        locale=OutputLanguage.ES.value,
        number=unpaid.invoice_number,
    )
    assert unpaid.invoice_number in invoice_note.message


@pytest.mark.parametrize("year", tuple(filing_year_envelope().years))
def test_a_box_held_by_an_invoice_and_a_movement_counts_both(
    year: int, authority_operation: PinnedAuthorityOperation
) -> None:
    unpaid = received(date(year, 2, 1), linked=())
    invoices = InMemoryInvoiceCatalogueRepository()
    invoices.save(build_invoice_catalogue((unpaid,)), operation=authority_operation)
    undated = _expense(year, "licencia", Decimal("40.00"), "EUR", operation=authority_operation)

    resolution = _resolve_in_spanish(
        (*_reporter_ledger(year, operation=authority_operation), undated), year, invoices, operation=authority_operation
    )

    (box_note,) = [
        d for d in resolution.diagnostics if d.reason == "unresolved_binding" and d.binding_id == _EXPENSES_BINDING
    ]
    assert box_note.fact is not None
    assert box_note.fact.sentence is CalculationNoteSentence.EXPENSE_ITEMS_UNPLACED
    assert dict(box_note.fact.values) == {"invoices": "1", "movements": "1"}
    assert set(box_note.fact.row_refs) == {undated.transaction_id, unpaid.invoice_id}
    notes = {d.source_ref for d in resolution.diagnostics if d.reason == "source_domain_not_ready"}
    assert {f"transaction:{undated.transaction_id}", f"invoice:{unpaid.invoice_id}"} <= notes
