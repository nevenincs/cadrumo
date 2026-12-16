"""A Modelo 130 quarter runs under accrual when no imputation criterion is stated, and names a contradictory one.

A professional in estimación directa simplificada (IAE 763) whose profile states no
imputation criterion for the year, as a setup that skipped the question leaves it,
keeps one quarter's records: a sale of base 2.000,00 + 21 % IVA collected in the
quarter, and a software subscription of base 100,00 + 21 % paid in the quarter, each
movement linked to its invoice and classified Empresarial, plus two October movements
outside the quarter. Worked by hand for the third quarter:

* RIRPF art. 7 places income and expense by accrual unless cash is elected. Both
  invoices accrue and are paid inside 1 January to 30 September, so either criterion
  puts them in the cumulative window: box 01 is 2.000,00 and the expenses before the
  simplified provision are 100,00.
* RD 439/2007 art. 30.2.4.ª adds 5 % of the net income before it, 5 % of 1.900,00 =
  95,00 (under the 2.000 euro cap), so box 02 is 195,00, box 03 1.805,00 and box 04,
  20 % of it (art. 110.1.a), 361,00.
* Neither invoice states a retención, so box 06 is 0,00 and box 07 is 361,00 with
  nothing paid before. Last year's net activity income of 8.000,00 is at most
  9.000,00, so art. 110.3.c lowers the payment by 100,00 (box 13), and with no negative
  results to carry box 19 is 261,00.
* Collected only in October, the sale is income of the quarter under accrual and of the
  next one under cash. With no election the law imputes by accrual, so box 01 is
  2.000,00, and so is the expense paid in October deducted in the quarter. A profile
  stating both criteria for the year settles neither: box 01 cannot be read, and the
  note on it, and on the retenciones handed to box 06, names the profile fact and leads
  to the profile. The same holds for the expense paid in October.

Synthetic records only; the real source mesh, encrypted store and published authority.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.invoices.catalogue_creation import build_catalogue_invoice
from cadrumo.application.invoices.transaction_linking import link_invoice_transaction_catalogues
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.calculation_notes import fact_locale_key
from cadrumo.application.modelo.source_policy import SourceSurface
from cadrumo.application.modelo.work_form_findings import ModeloFormAttention
from cadrumo.application.modelo.work_form_issue_lines import ModeloFormIssueLine, form_issue_lines
from cadrumo.application.modelo.work_form_service import load_modelo_work_form
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_profile_facts
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo.domain.modelos.calculation_revision_sources import CalculationNoteSentence
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from cadrumo.domain.user_profile.labels import profile_field_label_key
from cadrumo.domain.user_profile.tests.imputation_criterion_facts import conflicting_criterion_facts
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_persona_profile
from ....domain.calculations.registry.authority import bundled_indexed_authority

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440157"
#: Estimación directa simplificada, one professional activity of IAE 763.
_PERSONA = "intracomunitario-desarrollador"
_CRITERION = "irpf.activity_income_imputation_criterion"
_QUARTER = "3T"
_INCOME = "modelo-130-actividad-economica-ingresos-cumulative"
_EXPENSES = "modelo-130-actividad-economica-gastos-cumulative"
_WITHHOLDING = "modelo-130-actividad-economica-retenciones-cumulative"
_STATED = {
    "modelo-130-pagos-fraccionados-anteriores": Decimal("0.00"),
    "modelo-130-resultados-negativos-anteriores": Decimal("0.00"),
    "irpf.previous_year_economic_activity_net_income": Decimal("8000.00"),
}


def _year() -> int:
    """The newest supported filing year, read from the registry envelope."""
    return filing_year_envelope().horizon


def _kept_at() -> datetime:
    return datetime(_year(), 11, 30, 9, 0, tzinfo=UTC)


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _invoice(kind: InvoiceKind, number: str, on: date, base: Decimal) -> Invoice:
    issued = kind is InvoiceKind.ISSUED
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=kind,
            counterparty_name="Alfa SL" if issued else "Cloud Ejemplo SA",
            counterparty_tax_id="B00010009" if issued else "A00010025",
            counterparty_country="ES",
            invoice_number=number,
            issued_at=on,
            taxable_base=base,
            iva_rate=Decimal("21"),
            currency="EUR",
            retention_amount=None,
            iva_category=None,
            rate_provider=build_catalogue_creation_ports(bucket_id=_BUCKET, operation=operation).rate_provider,
            operation=operation,
        )


def _movement(name: str, on: date, amount: Decimal, *, incoming: bool) -> Transaction:
    """A business movement as the ledger records it by hand: an income takes no spending category."""
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=name,
                booked_date=on,
                value_date=on,
                amount=amount,
                currency="EUR",
                counterparty="Contraparte",
                description=name,
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="d" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=_kept_at(),
                    provider_name="manual",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.INCOMING if incoming else TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": None if incoming else SpendingCategory.from_registry("software_suscripcion"),
            "classified_at": _kept_at(),
            "classified_by": "manual",
        }
    )


@dataclass(frozen=True)
class _Quarter:
    boxes: dict[str, Decimal]
    flagged: dict[str, str | None]
    lines: tuple[ModeloFormIssueLine, ...]

    def box(self, casilla_id: str) -> Decimal | None:
        return self.boxes.get(casilla_id)

    def line(self, box: str) -> ModeloFormIssueLine:
        (found,) = [line for line in self.lines if line.box == box and line.from_calculation]
        return found


def _calculate(
    secure_objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    *,
    sale_paid: date,
    purchase_paid: date,
    sale_cash: Decimal = Decimal("2420.00"),
    facts: tuple[UserProfileFact, ...] = (),
) -> _Quarter:
    year = _year()
    seed_persona_profile(_PERSONA, bucket_id=_BUCKET, at=_kept_at(), facts=facts)
    sale = _invoice(InvoiceKind.ISSUED, "V-0901", date(year, 9, 15), Decimal("2000.00"))
    purchase = _invoice(InvoiceKind.RECEIVED, "C-0901", date(year, 9, 20), Decimal("100.00"))
    income = _movement("cobro-v-0901", sale_paid, sale_cash, incoming=True)
    expense = _movement("pago-c-0901", purchase_paid, Decimal("121.00"), incoming=False)
    later = (
        _movement("cobro-octubre", date(year, 10, 5), Decimal("500.00"), incoming=True),
        _movement("pago-octubre", date(year, 10, 8), Decimal("60.00"), incoming=False),
    )
    linked = link_invoice_transaction_catalogues(
        InvoiceCatalogue.model_validate({"invoices": {sale.invoice_id: sale, purchase.invoice_id: purchase}}),
        TransactionCatalogue.from_transactions((income, expense, *later), authority=operation),
        invoice_id=sale.invoice_id,
        transaction_id=income.transaction_id,
    )
    linked = link_invoice_transaction_catalogues(
        linked.invoices, linked.transactions, invoice_id=purchase.invoice_id, transaction_id=expense.transaction_id
    )
    work_units = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    calculations = CalculationRevisionCatalogueRepository(objects=secure_objects)
    events = BucketEventHistoryRepository(objects=secure_objects)
    transactions = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    invoices.save(linked.invoices, operation=operation)
    transactions.save(linked.transactions, operation=operation)
    snapshot = published_authority_operation().snapshot("130", filing_year=year, period=_QUARTER)
    unit = create_work_unit(
        bucket_id=_BUCKET,
        modelo="130",
        filing_year=year,
        period=Period.from_year_and_code(year, _QUARTER),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=work_units, bucket_event_repository=events),
        clock=_kept_at(),
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=work_units,
        calculation_repository=calculations,
        bucket_event_repository=events,
        transaction_repository=transactions,
        invoice_repository=invoices,
    ) as ports:
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            unit.work_unit_id, actor="operator-A", binding_values=_STATED, ports=ports, clock=_kept_at()
        )
    form = load_modelo_work_form(
        unit.bucket_id,
        unit.modelo,
        unit.filing_year,
        unit.period,
        operation=operation,
        work_unit_repository=work_units,
        calculation_repository=calculations,
        verification_repository=VerificationReportCatalogueRepository(objects=secure_objects),
        admission=None,
        language=OutputLanguage.ES,
    ).form
    return _Quarter(
        boxes={str(key): value for key, value in result.revision.casilla_values.items()},
        flagged={
            str(diagnostic.binding_id): diagnostic.casilla_id
            for diagnostic in result.source_diagnostics
            if diagnostic.reason == "unresolved_binding" and diagnostic.binding_id is not None
        },
        lines=form_issue_lines(form, OutputLanguage.ES),
    )


def _criterion_named(line: ModeloFormIssueLine, box: str) -> None:
    """The line names the criterion and the ejercicio it is needed for: one stated for another year answers nothing."""
    label = tr(profile_field_label_key("irpf", "activity_income_imputation_criterion"), locale=OutputLanguage.ES.value)
    sentence = fact_locale_key(CalculationNoteSentence.PROFILE_FACT_UNRECORDED_FOR_EJERCICIO)
    assert line.message == tr(sentence, locale=OutputLanguage.ES.value, box=box, field=label, ejercicio=str(_year()))
    assert line.message == (
        f"Para calcular la casilla {box}, registra en tu perfil: {label}, para el ejercicio {_year()}."
    )
    assert line.surface is SourceSurface.PROFILE


def test_the_setup_persona_states_no_criterion_for_the_year() -> None:
    """The quarter's profile is one a setup that skipped the election leaves: no criterion dated in the year."""
    year = _year()
    dated = [
        fact
        for fact in persona_profile_facts(_PERSONA)
        if fact.path == _CRITERION
        and (fact.valid_from is None or fact.valid_from.year <= year)
        and (fact.valid_to is None or fact.valid_to.year >= year)
    ]
    assert dated == []


def test_a_quarter_both_criteria_place_alike_is_worked_out_without_the_criterion(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    year = _year()
    quarter = _calculate(secure_objects, operation, sale_paid=date(year, 9, 15), purchase_paid=date(year, 9, 20))

    assert not {_INCOME, _EXPENSES, _WITHHOLDING}.intersection(quarter.flagged)
    assert quarter.box("01") == Decimal("2000.00")
    assert quarter.box("gastos-deducibles-previos") == Decimal("100.00")
    assert quarter.box("provisiones-gastos-dificil-justificacion") == Decimal("95.00")
    assert quarter.box("02") == Decimal("195.00")
    assert quarter.box("03") == Decimal("1805.00")
    assert quarter.box("04") == Decimal("361.00")
    assert quarter.box("06") == Decimal("0")
    assert quarter.box("07") == Decimal("361.00")
    assert quarter.box("13") == Decimal("100.00")
    assert quarter.box("19") == Decimal("261.00")
    assert not [line for line in quarter.lines if line.level is ModeloFormAttention.BLOCKS]


def test_a_sale_collected_after_the_quarter_names_the_criterion_on_its_boxes(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    year = _year()
    quarter = _calculate(
        secure_objects,
        operation,
        sale_paid=date(year, 10, 2),
        purchase_paid=date(year, 9, 20),
        facts=conflicting_criterion_facts(year),
    )

    assert quarter.flagged[_INCOME] == "01"
    assert quarter.flagged[_WITHHOLDING] == "06"
    assert _EXPENSES not in quarter.flagged
    assert quarter.box("01") is None
    assert quarter.box("gastos-deducibles-previos") == Decimal("100.00")
    _criterion_named(quarter.line("01"), "01")
    _criterion_named(quarter.line("06"), "06")


def test_an_expense_paid_after_the_quarter_names_the_criterion_on_the_box_it_feeds(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    year = _year()
    quarter = _calculate(
        secure_objects,
        operation,
        sale_paid=date(year, 9, 15),
        purchase_paid=date(year, 10, 2),
        facts=conflicting_criterion_facts(year),
    )

    assert quarter.flagged == {_EXPENSES: "gastos-deducibles-previos"}
    assert quarter.box("01") == Decimal("2000.00")
    assert quarter.box("gastos-deducibles-previos") is None
    assert quarter.box("02") is None
    (line,) = [
        line
        for line in quarter.lines
        if line.from_calculation and line.box is None and line.level is ModeloFormAttention.BLOCKS
    ]
    _criterion_named(line, "02")


@pytest.mark.parametrize("stated_years_back", [None, 0, 1], ids=["no-election", "accrual", "accrual-last-year-only"])
def test_accrual_places_the_late_paid_sale_and_expense_in_their_quarter(
    secure_objects: SecureObjectRepository, stated_years_back: int | None, *, operation: PinnedAuthorityOperation
) -> None:
    year = _year()
    facts: tuple[UserProfileFact, ...] = ()
    if stated_years_back is not None:
        stated = year - stated_years_back
        window = {"valid_from": date(stated, 1, 1), "valid_to": date(stated, 12, 31)}
        facts = (UserProfileFact.model_validate({"path": _CRITERION, "value": "devengo", **window}),)
    quarter = _calculate(
        secure_objects, operation, sale_paid=date(year, 10, 2), purchase_paid=date(year, 10, 2), facts=facts
    )

    assert not {_INCOME, _EXPENSES, _WITHHOLDING}.intersection(quarter.flagged)
    assert quarter.box("01") == Decimal("2000.00")
    assert quarter.box("gastos-deducibles-previos") == Decimal("100.00")
    assert quarter.box("04") == Decimal("361.00")
    assert not [line for line in quarter.lines if line.level is ModeloFormAttention.BLOCKS]
