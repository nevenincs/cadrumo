"""A source advisory reads as the editor's findings list words it, and keeps its typed facts without an inferred action."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ....application.actividad_asset.tests.ledger_support import acquisition_transaction
from ....application.aggregation.iva_ledger import IvaLedgerAggregationIssue, IvaLedgerAggregationIssueReason
from ....application.aggregation.modelo_bindings_iva import selected_scope_iva_evidence_diagnostics
from ....application.aggregation.source_mesh import CalculationSourceDiagnostic, CalculationSourceRow
from ....application.aggregation.tests.ledger_source_mesh_support import InMemoryTransactionCatalogueRepository
from ....application.aggregation.tests.received_invoice_withholding_support import InvoiceReader
from ....application.modelo.diagnostic_row_subjects import with_row_subjects
from ....application.modelo.value_presentation import format_casilla_value
from ....core.config import override_settings
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import lookup_translation, tr
from ....core.json_contract import NoticeSeverity
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..modelo_rendering import source_diagnostic_notice
from ..modelo_work_calculate_cli import work_calculate_source_advisory_output

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_REASON = "rate_boxes_underaccount_total"
_MESSAGE = (
    "120.00 of the super_reduced iva_amount_sum declared in "
    "'iva.anual.repercutido.super-reducido' (420.00) reaches no rate box"
)
_REMEDY = "Record the IVA rate on the ledger rows that lack one, then recalculate"


def _ledger(*rows: Transaction, authority: GovernedFactSource) -> InMemoryTransactionCatalogueRepository:
    ledger = InMemoryTransactionCatalogueRepository(bucket_id="source-advisory-notice")
    ledger.save(
        TransactionCatalogue.from_transactions(rows, authority=authority), operation=pinned_operation_for_tests()
    )
    return ledger


def _rate_box_diagnostic() -> CalculationSourceDiagnostic:
    return CalculationSourceDiagnostic(
        reason=_REASON,
        source_kind="ledger_iva_aggregation",
        message=_MESSAGE,
        remedy=_REMEDY,
    )


def test_the_advisory_becomes_a_non_action_notice_worded_by_its_reason_with_its_account_in_context() -> None:
    with override_settings(cadrumo_output_language="en"):
        notice = source_diagnostic_notice(_rate_box_diagnostic(), code="modelo.work.calculate.source_advisory")

    context = notice.context
    assert context is not None, "the advisory reached the operator with no structured provenance"
    assert context["reason"] == _REASON
    assert context["source_kind"] == "ledger_iva_aggregation"
    assert context["level"] == "blocks"
    assert context["detail"] == _MESSAGE
    assert context["remedy"] == _REMEDY
    assert notice.action is None
    assert notice.severity is NoticeSeverity.WARNING
    expected_template = lookup_translation(
        "application.modelo.calc_diagnostic.rate_boxes_underaccount_total.what", locale="en"
    )
    assert expected_template is not None
    assert notice.message == expected_template.format(box="without a number")


def test_the_text_line_names_the_level_what_happened_and_what_to_do_without_the_account() -> None:
    with override_settings(cadrumo_output_language="en"):
        notices, lines = work_calculate_source_advisory_output((_rate_box_diagnostic(),))

    assert notices[0].action is None
    expected_template = lookup_translation(
        "application.modelo.calc_diagnostic.rate_boxes_underaccount_total.what", locale="en"
    )
    assert expected_template is not None
    expected_what = expected_template.format(box="without a number")
    expected_remedy = lookup_translation(
        "application.modelo.calc_diagnostic.rate_boxes_underaccount_total.what_to_do", locale="en"
    )
    assert expected_remedy is not None
    assert lines == [f"Blocks filing: {expected_what} {expected_remedy}"]
    assert _MESSAGE not in lines[0]
    assert _REMEDY not in lines[0]


def test_a_note_for_the_filers_information_is_not_a_warning() -> None:
    information = CalculationSourceDiagnostic(reason="oss_no_live_source", source_kind="oss", message="no OSS invoice")
    with override_settings(cadrumo_output_language="en"):
        notice = source_diagnostic_notice(information, code="modelo.work.calculate.source_advisory")

    assert notice.severity is NoticeSeverity.INFO
    assert notice.context is not None
    assert notice.context["level"] == "info"


def test_a_calculation_with_no_advisory_emits_no_notice() -> None:
    """The negative control: a projector that always emitted one would pass above."""
    assert work_calculate_source_advisory_output(()) == ([], [])


def test_the_same_sentence_about_other_sources_stays_a_separate_advisory() -> None:
    first = _rate_box_diagnostic()
    other_source = first.model_copy(update={"source_kind": "ledger_renta_gastos_aggregation"})

    with override_settings(cadrumo_output_language="en"):
        notices, lines = work_calculate_source_advisory_output((first, other_source, first))

    assert [notice.context["source_kind"] for notice in notices if notice.context is not None] == [
        "ledger_iva_aggregation",
        "ledger_renta_gastos_aggregation",
    ]
    assert all("row_count" not in (notice.context or {}) for notice in notices)
    assert len(lines) == 1


def _held_row(source_ref: str, row: CalculationSourceRow | None) -> CalculationSourceDiagnostic:
    return CalculationSourceDiagnostic(
        reason="source_domain_not_ready",
        source_kind="ledger_renta_gastos_pago_fraccionado_aggregation",
        message=f"ledger row {source_ref} has no category",
        source_ref=source_ref,
        row=row,
    )


def test_one_advisory_raised_per_row_is_shown_once_naming_each_row() -> None:
    year = filing_year_envelope().horizon
    on = date(year, 3, 4)
    diagnostics = (
        _held_row("transaction:a", CalculationSourceRow.movement(on, Decimal("80.00"))),
        _held_row("transaction:b", CalculationSourceRow.movement(on, Decimal("45.10"))),
        _held_row("invoice:c", CalculationSourceRow(number="F-0042")),
        _held_row("transaction:d", None),
    )

    with override_settings(cadrumo_output_language="en"):
        notices, lines = work_calculate_source_advisory_output(diagnostics)
        single = source_diagnostic_notice(diagnostics[0], code="modelo.work.calculate.source_advisory")
        day = format_casilla_value(on, data_type="date", language=OutputLanguage.EN)
        eighty, forty_five = (
            format_casilla_value(Decimal(value), data_type="money", language=OutputLanguage.EN)
            for value in ("80.00", "45.10")
        )
        rows = "; ".join(
            (
                tr("cli.app.modelo.source_advisory.row_dated", date=day, amount=eighty),
                tr("cli.app.modelo.source_advisory.row_dated", date=day, amount=forty_five),
                tr("cli.app.modelo.source_advisory.row_numbered", number="F-0042"),
                tr("cli.app.modelo.source_advisory.unnamed_rows", count=1),
            )
        )
        expected = tr("cli.app.modelo.source_advisory.rows", what=single.message, count=4, rows=rows)

    (notice,) = notices
    assert notice.message == expected
    for words in (eighty, forty_five, "F-0042"):
        assert words in notice.message
    assert notice.context is not None
    assert notice.context["row_count"] == "4"
    assert notice.context["source_ref"] == "transaction:a, transaction:b, invoice:c, transaction:d"
    assert "detail" not in notice.context
    (line,) = lines
    assert expected in line


def test_a_single_row_keeps_its_own_account() -> None:
    (diagnostic,) = (_held_row("transaction:a", CalculationSourceRow(number="F-1")),)

    with override_settings(cadrumo_output_language="en"):
        (notice,), _lines = work_calculate_source_advisory_output((diagnostic,))

    assert notice.context is not None
    assert notice.context["detail"] == diagnostic.message
    assert "row_count" not in notice.context


def test_ten_movements_without_an_invoice_are_one_advisory_naming_each_movement() -> None:
    """The "gastos sin factura" case: the IVA resolver raises one diagnostic per movement."""
    movements = tuple(
        acquisition_transaction(
            provider_id=f"gasto-{index}",
            amount=Decimal(f"{10 + index}.50"),
            taxable_base=None,
            iva_amount=None,
            booked_date=date(filing_year_envelope().horizon, 2, 1 + index),
        )
        for index in range(10)
    )
    issues = tuple(
        IvaLedgerAggregationIssue(
            transaction_id=movement.transaction_id,
            reason=IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE,
            detail="no purchase invoice",
        )
        for movement in movements
    )
    diagnostics = with_row_subjects(
        selected_scope_iva_evidence_diagnostics(issues, resolver_id="ledger_iva"),
        transactions=_ledger(*movements, authority=pinned_operation_for_tests()),
        invoices=InvoiceReader(InvoiceCatalogue(invoices={})),
        operation=pinned_operation_for_tests(),
    )

    with override_settings(cadrumo_output_language="es"):
        notices, lines = work_calculate_source_advisory_output(diagnostics)
        labels = [
            tr(
                "cli.app.modelo.source_advisory.row_dated",
                date=format_casilla_value(movement.raw.booked_date, data_type="date", language=OutputLanguage.ES),
                amount=format_casilla_value(movement.raw.amount, data_type="money", language=OutputLanguage.ES),
            )
            for movement in movements
        ]

    (notice,) = notices
    (line,) = lines
    assert notice.context is not None
    assert notice.context["reason"] == "iva_deduction_withheld_without_invoice"
    assert notice.context["row_count"] == "10"
    for label in labels:
        assert label in notice.message
        assert label in line
    for movement in movements:
        assert movement.transaction_id not in notice.message
