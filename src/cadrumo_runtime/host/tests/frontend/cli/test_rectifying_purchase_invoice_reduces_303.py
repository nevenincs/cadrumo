"""A purchase credit note recorded as a catalogue rectificativa lowers the Modelo 303 deduction of its period.

A purchase document with a negative base is a factura rectificativa (RD 1619/2012
art. 15). Evidence keeps non-negative figures, so the ledger's evidence verb
refuses the minus sign and sends it to the invoice catalogue, which records the
rectification method, its direction and the invoice it rectifies. This proves
that route end to end: both invoices are added through the live command line and
an enrolled exact-profile worker, read back from the encrypted catalogue, and
screened for the period the rectificativa was received in, whose casillas 40 and
41 carry the reduction with the negative sign the Modelo 303 instructions require.

Every value is synthetic. A 100.00 base at 21 % is a 21.00 cuota, computed by hand.
"""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.application.aggregation.invoice_iva_source import period_invoice_iva_side
from cadrumo.application.aggregation.iva_ledger_apportionment import resolve_iva_ledger_binding_values
from cadrumo.application.invoices.catalogue_add_contracts import INVOICE_ADD_OPERATION_DEFINITION_ID
from cadrumo.application.ledger.tests.held_transaction_catalogue import HeldTransactionCatalogue
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.calculations.registry.invoice_legal_classification import (
    resolve_invoice_legal_classification_catalogue,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.tests.cli_text_output_support import line_value

from .native_api_cli_support import NativeApiCliSession
from .test_runtime_invoice_add import catalogue_after_password_login, native_invoice_runtime_session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.usefixtures("authority_operation"),
]

_YEAR = filing_year_envelope().horizon
_SUPPLIER_CIF = "B00010157"
_ORIGINAL_NUMBER = "2026-SINT-0001"
_BASE = Decimal("100.00")
_CUOTA = Decimal("21.00")
_Q2 = Period.from_year_and_code(_YEAR, "2T")
#: The semantic casillas the Modelo 303 form prints as 40 and 41.
_CASILLA_BASE = "iva.rectificacion-deducciones.interiores.base"
_CASILLA_CUOTA = "iva.rectificacion-deducciones.interiores"


def _add(session: NativeApiCliSession[None], *extra: str, number: str, issued_on: date) -> str:
    result = session.invoke_password(
        "app", "ledger", "invoice", "add",
        "--kind", "received",
        "--counterparty-nif", _SUPPLIER_CIF,
        "--counterparty-name", "Proveedor Ejemplo SL",
        "--invoice-number", number,
        "--invoice-date", issued_on.isoformat(),
        "--country-code", "ES",
        "--taxable-base", str(_BASE), "--iva-rate", "21", "--iva-category", "domestic_general",
        *extra,
        output_format="text",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    return line_value(result.output, "invoice_id")


def _period_casillas(
    invoices: tuple[Invoice, ...], bucket_id: str, period: Period, *, authority: GovernedFactSource
) -> dict[str, Decimal]:
    window = TransactionCatalogue.from_transactions((), authority=authority)
    with bundled_indexed_authority().operation() as operation:
        side = period_invoice_iva_side(
            invoices,
            bucket_id=bucket_id,
            period=period,
            window=window,
            repository=HeldTransactionCatalogue(window),
            operation=operation,
        )
        assert side.source.findings == ()
        revision = published_snapshot("303", filing_year=period.filing_year, period=period.registry_token).revision
        values = resolve_iva_ledger_binding_values(revision, side.source.observations, operation=operation)
    by_binding = {str(binding): amount for binding, amount in values.items()}
    return {
        str(casilla.id): by_binding[str(casilla.binding)]
        for casilla in revision.casillas
        if casilla.binding is not None and str(casilla.binding) in by_binding
    }


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_a_rectifying_purchase_invoice_reduces_the_303_deduction_of_its_period(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=frozenset({INVOICE_ADD_OPERATION_DEFINITION_ID})
    ) as session:
        issued_on = date(_YEAR, 5, 12)
        catalogue = resolve_invoice_legal_classification_catalogue(
            effective_date=issued_on, authority=authority_operation
        )
        original_id = _add(session, number=_ORIGINAL_NUMBER, issued_on=date(_YEAR, 2, 10))
        rectificativa_id = _add(
            session,
            "--invoice-class", "RECTIFICATIVA",
            "--series", "R",
            "--rectifies-invoice-number", _ORIGINAL_NUMBER,
            "--rectification-method", str(catalogue.diferencia_token),
            "--rectification-cause", "art_80_dos",
            "--rectification-direction", str(catalogue.minoracion_token),
            "--document-received-on", date(_YEAR, 5, 20).isoformat(),
            number="2026-SINT-R001",
            issued_on=issued_on,
        )  # fmt: skip

        stored = catalogue_after_password_login(session.profile_id, authority_operation).invoices
        invoices = (stored[original_id], stored[rectificativa_id])

    values = _period_casillas(invoices, str(session.profile_id), _Q2, authority=authority_operation)
    assert values[_CASILLA_BASE] == -_BASE
    assert values[_CASILLA_CUOTA] == -_CUOTA
