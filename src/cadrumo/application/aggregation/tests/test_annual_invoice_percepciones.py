"""The Modelo 190 declares the retenciones of received invoices that its four Modelo 111 declare.

Hand-derived oracle (RIRPF art. 108.2: the resumen anual covers the year's
retenciones). A professional bills 300.00 with a 15 per cent retención of 45.00
in each of the first three quarters, paid net at 318.00 the day of issue: each
Modelo 111 declares 300.00 and 45.00, and the Modelo 190 one percepción of
900.00 and 135.00 under clave G, subclave 01 (Orden EHA/3127/2009, the general
rate of RIRPF art. 95.1).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import override

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.tests.withholding_zero_blocks import zeroed_withholding_blocks

from ....core.aggregation import BindingSourceKind, RetencionScheme
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.retencion_clave_catalogue import resolve_retencion_clave
from ....domain.calculations.registry.withholding_bindings import WithholdingObservation
from ....domain.invoices.models import Invoice
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from ..modelo_bindings_retenciones import RetencionesAggregationSourceResolver
from ..percepciones_observations_repository import PercepcionObservationPorts
from ..retencion_observations_repository import RetencionObservationPorts
from ..retenciones import RetencionObservation
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from ..withholding_source import WithholdingSourceResolver
from .received_invoice_withholding_support import (
    NATURAL_PERSON_PROFESSIONAL_NIF,
    PROFESSIONAL_COMPANY_NIF,
    MovementReader,
    invoice_catalogue_ports,
    paying_movement,
    received_invoice,
)
from .withholding_filer_profile_support import withholding_work_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_YEAR = filing_year_envelope().horizon
_QUARTERS = ("1T", "2T", "3T", "4T")
_Billed = tuple[Invoice, tuple[Transaction, ...]]


class _RetencionStore:
    """The periodic store: the rows captured in each window."""

    def __init__(self, rows: dict[str, tuple[RetencionObservation, ...]]) -> None:
        self._rows = rows

    def load_observations(self, modelo: str, period: Period) -> tuple[RetencionObservation, ...]:
        return self._rows.get(period.registry_token, ()) if modelo == "111" else ()

    def load_annual_source_observations(self, source_modelo: str, filing_year: int) -> tuple[RetencionObservation, ...]:
        raise AssertionError("the 190 reads its quarters one by one")

    def load_source_observations_through_year(
        self, source_modelo: str, last_filing_year: int
    ) -> tuple[RetencionObservation, ...]:
        raise AssertionError("the 190 has no disclosure phases")


class _PercepcionStore:
    """The annual detail store, holding the year's Modelo 111 projections."""

    def __init__(self, rows: tuple[WithholdingObservation, ...]) -> None:
        self._rows = rows

    def load_observations(self, modelo: str, period: Period) -> tuple[WithholdingObservation, ...]:
        raise AssertionError("the 190 reads the year's periodic projections")

    def load_annual_source_observations(
        self, source_modelo: str, filing_year: int
    ) -> tuple[WithholdingObservation, ...]:
        return self._rows if (source_modelo, filing_year) == ("111", _YEAR) else ()


def _billed(
    number: str,
    day: date,
    *,
    tax_id: str = NATURAL_PERSON_PROFESSIONAL_NIF,
    retencion: Decimal = Decimal("45.00"),
    rate: Decimal = Decimal("0.15"),
    payments: tuple[tuple[date, Decimal], ...] | None = None,
) -> _Billed:
    """Return a 300.00 professional fee and its payments, in full on ``day`` unless stated."""
    movements = tuple(
        paying_movement(f"{number}-{index}", paid_on, cash=cash, irpf_category="actividad_economica")
        for index, (paid_on, cash) in enumerate(payments or ((day, Decimal("363.00") - retencion),))
    )
    invoice = received_invoice(
        number,
        day,
        supplier="Pedro Gestor Ejemplo",
        tax_id=tax_id,
        base=Decimal("300.00"),
        retencion=retencion,
        rate=rate,
        linked=tuple(movement.transaction_id for movement in movements),
        bucket_id=_BUCKET,
    )
    return invoice, movements


def _three_quarters() -> tuple[_Billed, ...]:
    return tuple(_billed(f"GES-{month}", date(_YEAR, month, 10)) for month in (2, 5, 8))


def _ports(billed: tuple[_Billed, ...], operation: PinnedAuthorityOperation) -> InvoiceCatalogueReadPorts:
    return invoice_catalogue_ports(
        build_invoice_catalogue(tuple(invoice for invoice, _ in billed)),
        TransactionCatalogue.from_transactions(
            tuple(movement for _, movements in billed for movement in movements), authority=operation
        ),
    )


def _context(modelo: str, token: str, operation: PinnedAuthorityOperation) -> CalculationSourceContext:
    return CalculationSourceContext(
        operation=operation,
        bucket_id=_BUCKET,
        modelo=modelo,
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, token),
        revision=published_snapshot(modelo, filing_year=_YEAR, period=token).revision,
        profile=withholding_work_profile(operation),
    )


def _annual(
    billed: tuple[_Billed, ...],
    operation: PinnedAuthorityOperation,
    *,
    retenciones: dict[str, tuple[RetencionObservation, ...]] | None = None,
    percepciones: tuple[WithholdingObservation, ...] = (),
) -> CalculationSourceResolution:
    return WithholdingSourceResolver(
        ports=PercepcionObservationPorts(repository=_PercepcionStore(percepciones)),
        retencion_ports=RetencionObservationPorts(repository=_RetencionStore(retenciones or {})),
        invoice_catalogue=_ports(billed, operation),
    ).resolve(_context("190", "0A", operation))


def _periodic_totals(
    billed: tuple[_Billed, ...],
    operation: PinnedAuthorityOperation,
    *,
    retenciones: dict[str, tuple[RetencionObservation, ...]] | None = None,
) -> tuple[Decimal, Decimal]:
    """Sum the activity base and retención boxes the four Modelo 111 resolve."""
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=_RetencionStore(retenciones or {})),
        invoice_catalogue=_ports(billed, operation),
    )
    base = retencion = Decimal("0")
    for token in _QUARTERS:
        period = Period.from_year_and_code(_YEAR, token)
        stored = (retenciones or {}).get(token, ())
        read = resolver.invoice_stated_withholding(
            bucket_id=_BUCKET, modelo="111", period=period, stored=stored, authority=operation
        )
        aggregation = resolver.aggregate("111", (*stored, *read.observations), period=period, operation=operation)
        base += sum((row.total_taxable_base for row in aggregation.rollups), Decimal("0"))
        retencion += sum((row.total_retencion for row in aggregation.rollups), Decimal("0"))
    return base, retencion


def _rows(resolution: CalculationSourceResolution, field: str) -> list[object]:
    """Return the annual records' values of one ``modelo-190-perceptor-row-*`` binding, in record order."""
    cells = {
        index: value
        for (binding_id, index), value in resolution.row_binding_values.items()
        if str(binding_id) == f"modelo-190-perceptor-row-{field}"
    }
    return [cells[index] for index in sorted(cells)]


def _captured(
    invoice: Invoice, day: date, operation: PinnedAuthorityOperation
) -> tuple[RetencionObservation, WithholdingObservation]:
    """Return the pair of rows a capture of ``invoice`` stores: its retención and its annual detail."""
    return (
        RetencionObservation(
            source_kind=BindingSourceKind.PAYABLE_INVOICE,
            source_object_id=invoice.invoice_id,
            perceptor_nif=NATURAL_PERSON_PROFESSIONAL_NIF,
            perceptor_name="Pedro Gestor Ejemplo",
            scheme=RetencionScheme("actividades_profesionales"),
            taxable_base=Decimal("300.00"),
            retencion_amount=Decimal("45.00"),
            accrued_on=day.isoformat(),
        ),
        WithholdingObservation(
            source_id=invoice.invoice_id,
            source_allocation_id="captured",
            perceptor_tax_id=NATURAL_PERSON_PROFESSIONAL_NIF,
            transaction_date=day,
            clave=resolve_retencion_clave("G", day, authority=operation),
            subclave="01",
            percibido_dinerario=Decimal("300.00"),
            retencion_practicada=Decimal("45.00"),
            base_retenciones=Decimal("300.00"),
            **zeroed_withholding_blocks(),
        ),
    )


def test_the_190_declares_what_the_four_111_declare_as_one_percepcion(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    billed = _three_quarters()

    annual = _annual(billed, authority_operation)

    assert _periodic_totals(billed, authority_operation) == (Decimal("900.00"), Decimal("135.00"))
    assert _rows(annual, "clave") == ["G"]
    assert _rows(annual, "subclave") == ["01"]
    assert _rows(annual, "percibido-dinerario") == [Decimal("900.00")]
    assert _rows(annual, "retencion-practicada") == [Decimal("135.00")]
    assert annual.binding_values["modelo-190-percepciones-anual"] == Decimal("1")
    assert annual.diagnostics == ()


def test_a_captured_invoice_is_counted_once(authority_operation: PinnedAuthorityOperation) -> None:
    billed = _three_quarters()
    retencion, percepcion = _captured(billed[1][0], date(_YEAR, 5, 10), authority_operation)
    stored: dict[str, tuple[RetencionObservation, ...]] = {"2T": (retencion,)}

    annual = _annual(billed, authority_operation, retenciones=stored, percepciones=(percepcion,))

    assert _periodic_totals(billed, authority_operation, retenciones=stored) == (Decimal("900.00"), Decimal("135.00"))
    assert _rows(annual, "percibido-dinerario") == [Decimal("900.00")]
    assert _rows(annual, "retencion-practicada") == [Decimal("135.00")]
    assert annual.diagnostics == ()


def test_a_finding_of_a_quarter_holds_the_190_back(authority_operation: PinnedAuthorityOperation) -> None:
    paid_twice = ((date(_YEAR, 7, 10), Decimal("159.00")), (date(_YEAR, 11, 10), Decimal("159.00")))
    slp = _billed("SLP-7", date(_YEAR, 7, 10), tax_id=PROFESSIONAL_COMPANY_NIF, payments=paid_twice)
    billed = (*_three_quarters(), slp)

    annual = _annual(billed, authority_operation)

    assert _rows(annual, "retencion-practicada") == [Decimal("135.00")]
    assert [(note.reason, note.fact.sentence if note.fact else None) for note in annual.diagnostics] == [
        ("source_domain_not_ready", CalculationNoteSentence.WITHHOLDING_INVOICE_ENTITY_PROFESSIONAL_FEE)
    ]


def test_an_invoice_paid_across_two_quarters_is_declared_whole_and_not_named(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    halves = ((date(_YEAR, 2, 10), Decimal("159.00")), (date(_YEAR, 5, 10), Decimal("159.00")))
    billed = (_billed("GES-2", date(_YEAR, 2, 10), payments=halves),)

    annual = _annual(billed, authority_operation)

    assert _rows(annual, "percibido-dinerario") == [Decimal("300.00")]
    assert _rows(annual, "retencion-practicada") == [Decimal("45.00")]
    assert annual.diagnostics == ()


def test_an_invoice_still_partly_paid_at_year_end_is_named_once_with_the_years_share(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    thirds = ((date(_YEAR, 2, 10), Decimal("106.00")), (date(_YEAR, 5, 10), Decimal("106.00")))
    billed = (_billed("GES-2", date(_YEAR, 2, 10), payments=thirds),)

    annual = _annual(billed, authority_operation)

    assert _rows(annual, "retencion-practicada") == [Decimal("30.00")]
    assert [note.reason for note in annual.diagnostics] == ["withholding_invoice_partly_paid"]
    fact = annual.diagnostics[0].fact
    assert fact is not None
    assert dict(fact.values)["paid"] == "30.00"
    assert dict(fact.values)["remainder"] == "15.00"


def test_a_rate_several_subclaves_share_declares_the_amounts_and_names_the_missing_subclave(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """RIRPF art. 95.1 gives 7 per cent to subclaves 02, 03 and 04 alike: 21.00 on 300.00."""
    billed = (_billed("NEW-2", date(_YEAR, 2, 10), retencion=Decimal("21.00"), rate=Decimal("0.07")),)

    annual = _annual(billed, authority_operation)

    assert _periodic_totals(billed, authority_operation) == (Decimal("300.00"), Decimal("21.00"))
    assert _rows(annual, "clave") == ["G"]
    assert _rows(annual, "subclave") == []
    assert _rows(annual, "retencion-practicada") == [Decimal("21.00")]
    assert [(note.reason, note.fact.sentence if note.fact else None) for note in annual.diagnostics] == [
        ("source_domain_not_ready", CalculationNoteSentence.WITHHOLDING_INVOICE_SUBCLAVE_UNSTATED)
    ]


class _CountedMovements(MovementReader):
    """A movement reader that records how often its movements are read by key."""

    def __init__(self, catalogue: TransactionCatalogue) -> None:
        super().__init__(catalogue)
        self.reads = 0

    @override
    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        self.reads += 1
        return super().load_by_ids(transaction_ids, operation=operation)


def test_the_four_quarters_share_one_read_of_the_paying_movements(operation: PinnedAuthorityOperation) -> None:
    ports = _ports(_three_quarters(), operation)
    counted = _CountedMovements(
        TransactionCatalogue.from_transactions(
            tuple(movement for _, movements in _three_quarters() for movement in movements), authority=operation
        )
    )

    resolution = WithholdingSourceResolver(
        ports=PercepcionObservationPorts(repository=_PercepcionStore(())),
        retencion_ports=RetencionObservationPorts(repository=_RetencionStore({})),
        invoice_catalogue=InvoiceCatalogueReadPorts(invoice_reader=ports.invoice_reader, transaction_reader=counted),
    ).resolve(_context("190", "0A", operation))

    assert counted.reads == 1
    assert _rows(resolution, "retencion-practicada") == _rows(
        _annual(_three_quarters(), operation), "retencion-practicada"
    )
