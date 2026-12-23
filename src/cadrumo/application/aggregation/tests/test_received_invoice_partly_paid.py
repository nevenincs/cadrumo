"""A partly paid received invoice is declared in proportion and named.

RIRPF art. 78: the obligation to withhold arises when the income is paid. Hand
oracle: a professional bills 1000.00 plus 21 per cent IVA and withholds 15 per
cent, 150.00, so 1060.00 is payable. A payment of 530.00 is half of it: base
500.00, retención 75.00, with 75.00 still to declare.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.models import Invoice
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.models import TransactionCatalogue
from ...modelo.bucket_unrouted_source_issues import unrouted_source_issues
from ...modelo.calculation_notes import (
    CALCULATION_NOTE_ATTENTION,
    RECORDS_REASONS,
    note_fact_text,
)
from ...modelo.printed_boxes import PrintedBoxes
from ...modelo.work_form_findings import ModeloFormAttention
from ..errors import RetencionesWindowUnplacedError
from ..modelo_bindings_retenciones import RetencionesAggregationSourceResolver
from ..received_invoice_withholding import (
    ReceivedInvoiceWithholding,
    ReceivedInvoiceWithholdingFindingKind,
    received_invoice_withholding,
)
from ..retencion_observations_repository import RetencionObservationPorts
from ..source_mesh import CalculationSourceContext
from .received_invoice_withholding_support import (
    NATURAL_PERSON_PROFESSIONAL_NIF,
    EmptyRetencionStore,
    invoice_catalogue_ports,
    paying_movement,
    received_invoice,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbb0112"
_YEAR = filing_year_envelope().horizon
_FIRST = (date(_YEAR, 2, 10), Decimal("530.00"))
_SECOND = (date(_YEAR, 5, 12), Decimal("530.00"))


def _paid(
    *payments: tuple[date, Decimal],
    operation: PinnedAuthorityOperation,
    irpf_category: str | None = "actividad_economica",
) -> tuple[Invoice, TransactionCatalogue]:
    movements = tuple(
        paying_movement(f"PAGO-{index}", day, cash=cash, irpf_category=irpf_category)
        for index, (day, cash) in enumerate(payments)
    )
    invoice = received_invoice(
        "P-0007",
        date(_YEAR, 2, 1),
        supplier="Profesional Ejemplo",
        tax_id=NATURAL_PERSON_PROFESSIONAL_NIF,
        base=Decimal("1000.00"),
        retencion=Decimal("150.00"),
        rate=Decimal("0.15"),
        linked=tuple(movement.transaction_id for movement in movements),
        bucket_id=_BUCKET,
    )
    return invoice, TransactionCatalogue.from_transactions(movements, authority=operation)


def _read(
    invoice: Invoice, movements: TransactionCatalogue, period: str, operation: PinnedAuthorityOperation
) -> ReceivedInvoiceWithholding:
    return received_invoice_withholding(
        build_invoice_catalogue((invoice,)),
        movements,
        bucket_id=_BUCKET,
        modelo="111",
        period=Period.from_year_and_code(_YEAR, period),
        captured_invoice_ids=frozenset(),
        authority=operation,
    )


def test_half_paid_declares_half_and_names_the_invoice_and_both_shares(operation: PinnedAuthorityOperation) -> None:
    invoice, movements = _paid(_FIRST, operation=operation)

    read = _read(invoice, movements, "1T", operation)

    assert [(row.taxable_base, row.retencion_amount) for row in read.observations] == [
        (Decimal("500.00"), Decimal("75.00"))
    ]
    (finding,) = read.findings
    assert finding.kind is ReceivedInvoiceWithholdingFindingKind.PARTLY_PAID
    assert not finding.blocking
    assert finding.invoice_id == invoice.invoice_id
    assert (finding.retencion, finding.recognised_retencion, finding.outstanding_retencion) == (
        Decimal("150.00"),
        Decimal("75.00"),
        Decimal("75.00"),
    )


def test_the_payment_that_completes_the_invoice_leaves_nothing_to_name(operation: PinnedAuthorityOperation) -> None:
    invoice, movements = _paid(_FIRST, _SECOND, operation=operation)

    first, second = (_read(invoice, movements, period, operation) for period in ("1T", "2T"))

    # A later payment changes neither what the first quarter declares nor what it left out.
    assert [finding.outstanding_retencion for finding in first.findings] == [Decimal("75.00")]
    assert [row.retencion_amount for row in second.observations] == [Decimal("75.00")]
    assert second.findings == ()


def test_a_later_quarter_that_declares_another_share_names_the_invoice_again(
    operation: PinnedAuthorityOperation,
) -> None:
    quarter_share = Decimal("265.00")
    invoice, movements = _paid((_FIRST[0], quarter_share), (_SECOND[0], quarter_share), operation=operation)

    second = _read(invoice, movements, "2T", operation)

    (finding,) = second.findings
    assert (finding.recognised_retencion, finding.outstanding_retencion) == (Decimal("37.50"), Decimal("75.00"))


def test_a_quarter_without_a_payment_of_the_invoice_names_nothing(operation: PinnedAuthorityOperation) -> None:
    invoice, movements = _paid(_FIRST, operation=operation)

    assert _read(invoice, movements, "3T", operation) == ReceivedInvoiceWithholding(observations=(), findings=())


def test_a_fully_paid_invoice_names_nothing(operation: PinnedAuthorityOperation) -> None:
    invoice, movements = _paid((_FIRST[0], Decimal("1060.00")), operation=operation)

    read = _read(invoice, movements, "1T", operation)

    assert [row.retencion_amount for row in read.observations] == [Decimal("150.00")]
    assert read.findings == ()


def test_an_undeclared_income_kind_refuses_every_quarter_that_paid_a_share_and_no_other(
    operation: PinnedAuthorityOperation,
) -> None:
    """Each payment recognises its share (RIRPF art. 78), so no quarter that made one settles at zero in silence."""
    quarter_share = Decimal("265.00")
    invoice, movements = _paid(
        (_FIRST[0], quarter_share), (_SECOND[0], quarter_share), operation=operation, irpf_category=None
    )
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(build_invoice_catalogue((invoice,)), movements),
    )

    refusals = {
        period: resolver.unworkable_window_refusal(
            CalculationSourceContext(
                bucket_id=_BUCKET,
                modelo="111",
                filing_year=_YEAR,
                period=Period.from_year_and_code(_YEAR, period),
                revision=published_snapshot("111", filing_year=_YEAR, period=period).revision,
                operation=operation,
            )
        )
        for period in ("1T", "2T", "3T")
    }

    for period in ("1T", "2T"):
        refusal = refusals[period]
        assert isinstance(refusal, RetencionesWindowUnplacedError), period
        assert invoice.invoice_number in str((refusal.context or {})["findings"]), period
    # A quarter that paid no share of it holds nothing to place, and still calculates at zero.
    assert refusals["3T"] is None


def test_the_calculation_keeps_its_figures_and_carries_the_note(operation: PinnedAuthorityOperation) -> None:
    invoice, movements = _paid(_FIRST, operation=operation)
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        invoice_catalogue=invoice_catalogue_ports(build_invoice_catalogue((invoice,)), movements),
    )

    context = CalculationSourceContext(
        bucket_id=_BUCKET,
        modelo="111",
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        revision=published_snapshot("111", filing_year=_YEAR, period="1T").revision,
        operation=operation,
    )

    # A partly paid invoice names only its declared share, so it never stops the calculation.
    assert resolver.unworkable_window_refusal(context) is None
    resolution = resolver.resolve(context)

    assert resolution.unresolved_binding_ids == ()
    assert {Decimal("500.00"), Decimal("75.00")} <= set(resolution.binding_values.values())
    (note,) = resolution.diagnostics
    assert note.reason == "withholding_invoice_partly_paid"
    assert note.source_ref == f"invoice:{invoice.invoice_id}"
    assert note.fact is not None
    assert note.fact.sentence is CalculationNoteSentence.WITHHOLDING_INVOICE_PARTLY_PAID
    assert dict(note.fact.values) == {
        "invoice": "P-0007",
        "counterparty": "Profesional Ejemplo",
        "amount": "150.00",
        "paid": "75.00",
        "remainder": "75.00",
    }
    # It is kept with the calculation, sits with the records and holds nothing back.
    (kept,) = unrouted_source_issues(resolution.diagnostics, PrintedBoxes(numbers={}))
    assert (kept.reason, kept.source_ref, kept.fact) == (note.reason, note.source_ref, note.fact)
    assert note.reason in RECORDS_REASONS
    assert CALCULATION_NOTE_ATTENTION[note.reason] is ModeloFormAttention.CHECK
    for language in OutputLanguage:
        words = note_fact_text(note.fact, locale=language.value)
        assert "P-0007" in words
        assert "Profesional Ejemplo" in words
        assert "{" not in words
