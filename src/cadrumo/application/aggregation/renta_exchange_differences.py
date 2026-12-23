"""Place the exchange difference of each foreign-currency collection in the boxes of the activity.

An issued invoice counts as income at its EUR value on its devengo date. What its collection brings
above or below that value is an exchange difference of the activity, imputed when it is collected
(LIRPF art. 14.2.e). A gain is further income and a loss a further expense, so the pago fraccionado
adds one to its income and the other to its expenses, and the annual return takes each in the box its
edition routes it to.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date
from decimal import Decimal
from functools import partial

from pydantic import BaseModel

from ...core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ...core.casilla_id import CasillaId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.tipos_actividad import TipoActividad
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.models import Transaction
from .invoice_iva_source import with_movement_side_links
from .renta_imputation import ImputationCriteria, WindowRowsReader, read_rows_touching_window
from .renta_income_classification import activity_income_share
from .renta_income_diagnostics import CollectionWindow, collection_exchange_differences
from .renta_income_models import CollectionExchangeDifference, CollectionExchangeGain
from .renta_shared_receipts import divide_shared_receipts, with_shared_payment_rows
from .source_mesh import CalculationSourceProvenance


class ExchangeDifferenceExpenseObservation(BaseModel):
    """One exchange difference as the expense families read it: a loss adds to its box, a gain states a reduction."""

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: str
    modelo: str
    period: str
    target_casilla_id: CasillaId
    deductible_amount: Decimal


def read_collection_exchange_differences(
    reader: WindowRowsReader,
    invoices: InvoiceCatalogue,
    *,
    bucket_id: str,
    period: Period,
    criteria: ImputationCriteria,
    activity_category_matcher: Callable[[Transaction], bool],
    employment_category_matcher: Callable[[Transaction], bool],
    excluded_activity_codes: frozenset[TipoActividad] = frozenset(),
    operation: PinnedAuthorityOperation,
) -> tuple[CollectionExchangeDifference, ...]:
    """Return the differences collected from the start of the period's year to its end, as the income ledger reads them.

    ``invoices`` is the :class:`InvoiceCatalogue`, the profile's invoice catalogue.
    """
    # The instalment accumulates from 1 January (RIRPF art. 110.2) and the annual return covers the whole year.
    window = CollectionWindow(date(period.filing_year, 1, 1), period.end_date, criteria)
    touching, _ = read_rows_touching_window(
        reader,
        invoices,
        kind=InvoiceKind.ISSUED,
        invoice_id_of=lambda row: row.invoice_id,
        start=window.start,
        end=window.end,
        criteria=criteria,
        operation=operation,
    )
    rows = with_shared_payment_rows(touching, invoices, reader, bucket_id=bucket_id, operation=operation)
    linked = InvoiceCatalogue(
        invoices={
            invoice.invoice_id: invoice for invoice in with_movement_side_links(tuple(invoices.values()), window=rows)
        }
    )
    receipts = divide_shared_receipts(rows, linked, bucket_id=bucket_id, authority=operation)
    return collection_exchange_differences(
        receipts.transactions,
        receipts.invoices,
        bucket_id=bucket_id,
        window=window,
        business_share=partial(
            activity_income_share,
            invoices=receipts.invoices,
            activity_category_matcher=activity_category_matcher,
            employment_category_matcher=employment_category_matcher,
        ),
        counts=lambda row: row.tipo_actividad not in excluded_activity_codes,
        authority=operation,
    )


def exchange_gains(
    differences: Iterable[CollectionExchangeDifference], *, target_casilla_id: CasillaId
) -> tuple[CollectionExchangeGain, ...]:
    """Return the counted gains as income of ``target_casilla_id``."""
    return tuple(
        CollectionExchangeGain(invoice_id=each.invoice_id, target_casilla_id=target_casilla_id, gain=each.amount_eur)
        for each in differences
        if each.counted and each.amount_eur > 0
    )


def exchange_expense_observations(
    differences: Iterable[CollectionExchangeDifference],
    *,
    modelo: str,
    period: str,
    gain_casilla_id: CasillaId | None,
    loss_casilla_id: CasillaId,
) -> tuple[ExchangeDifferenceExpenseObservation, ...]:
    """Return the counted differences as the expense family reads them.

    ``gain_casilla_id`` is ``None`` for a declaration whose income family takes the gains.
    """
    observations: list[ExchangeDifferenceExpenseObservation] = []
    for each in differences:
        target = gain_casilla_id if each.amount_eur > 0 else loss_casilla_id
        if not each.counted or target is None:
            continue
        observations.append(
            ExchangeDifferenceExpenseObservation(
                invoice_id=each.invoice_id,
                modelo=modelo,
                period=period,
                target_casilla_id=target,
                deductible_amount=-each.amount_eur,
            )
        )
    return tuple(observations)


def exchange_expense_provenance(
    observations: Iterable[ExchangeDifferenceExpenseObservation], *, resolver_id: str, source: BindingSourceKind
) -> tuple[CalculationSourceProvenance, ...]:
    """Trace each placed difference to the issued invoice whose collection made it."""
    return tuple(
        CalculationSourceProvenance(
            resolver_id=resolver_id,
            resolved_binding_source=source,
            contributor_source_kind=source.value,
            contributor_binding_source=source,
            lineage_role=CalculationSourceLineageRole.PRIMARY,
            source_ref=f"invoice:{each.invoice_id}",
            parent_source_ref=None,
            terminal_origin=TerminalOriginClass.LEDGER_AGGREGATE,
        )
        for each in observations
    )
