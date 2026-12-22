"""Readiness for the two inputs that bore no IVA: the RETA quota and an exempt premium.

Readiness is what a Modelo 303 calculation refuses on, so these rows have to
clear it or the quarter cannot be filed. A Social Security contribution sits
outside the IVA taxable event (LIVA art. 7) and an insurance premium is exempt
(LIVA art. 20.Uno.16); neither bore a cuota, so LIVA art. 92.Uno grants no
deduction on either and none needs classifying.

What readiness still owes the operator is the other three answers: an exempt
row's IVA substrate is asked for rather than inferred from the gross (the RETA
quota, outside the taxable event, owes none), a deduction claimed on
a cuota-less row is reported, and an ordinary taxable purchase still needs its
classification supplied at the ledger write.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....core.period import Period
from ....domain.iva.schema import IvaCategory, IvaExemptionArticle
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..preflight import LedgerPreflightIssueReason, preflight_transaction_catalogue
from .held_transaction_catalogue import HeldTransactionCatalogue
from .preflight_test_support import BUCKET_ID, Q2_2026, preflight_transaction

type _ZeroCuotaRowFactory = Callable[..., Transaction]
"""One of the two cuota-less rows, built by a case that varies its fields."""

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BOOKED = date(2026, 4, 5)
_RETA_QUOTA = Decimal("314.40")
_PREMIUM = Decimal("240.00")
_INVOICE_PROVENANCE: dict[str, object] = {
    "authority": "invoice_evidence",
    "source_locator": "invoice:REC-2026-1",
    "evidence_digest": "a" * 64,
}


def _zero_cuota_row(
    provider_id: str,
    *,
    amount: Decimal,
    iva_category: str,
    category_id: str,
    declare_substrate: bool = True,
    **updates: object,
) -> Transaction:
    """One received business row whose operation raised no IVA cuota."""
    row = preflight_transaction(
        provider_id,
        direction=TransactionDirection.OUTGOING,
        amount=amount,
        category_id=category_id,
        taxable_base=amount if declare_substrate else None,
        iva_rate=Decimal("0") if declare_substrate else None,
        iva_amount=Decimal("0") if declare_substrate else None,
        iva_category=IvaCategory(iva_category),
        booked_date=_BOOKED,
    )
    return Transaction.model_validate(row.model_dump() | updates) if updates else row


def _reta_quota(*, declare_substrate: bool = True, **updates: object) -> Transaction:
    return _zero_cuota_row(
        "reta-quota",
        amount=_RETA_QUOTA,
        iva_category="operacion_no_sujeta",
        category_id="cuotas_autonomos_ss",
        declare_substrate=declare_substrate,
        **updates,
    )


def _exempt_premium(*, declare_substrate: bool = True, **updates: object) -> Transaction:
    return _zero_cuota_row(
        "insurance-premium",
        amount=_PREMIUM,
        iva_category="domestic_exempt",
        category_id="seguros_responsabilidad_civil",
        declare_substrate=declare_substrate,
        exemption_article=IvaExemptionArticle("art_20_other"),
        **updates,
    )


def _reasons(
    *transactions: Transaction,
    period: Period = Q2_2026,
    operation: PinnedAuthorityOperation,
) -> list[LedgerPreflightIssueReason]:
    report = preflight_transaction_catalogue(
        invoices=(),
        movement_reader=HeldTransactionCatalogue(TransactionCatalogue.from_transactions((), authority=operation)),
        cash_accounting_enrolled=False,
        bucket_id=BUCKET_ID,
        period=period,
        transactions=TransactionCatalogue.from_transactions(transactions, authority=operation),
        operation=operation,
    )
    return [issue.reason for issue in report.issues]


def test_the_quarter_is_ready_with_both_zero_cuota_inputs(*, operation: PinnedAuthorityOperation) -> None:
    """The blocked quarter now clears readiness with both rows in it."""
    assert _reasons(_reta_quota(), _exempt_premium(), operation=operation) == []


def test_the_iva_substrate_is_still_asked_for_rather_than_inferred(*, operation: PinnedAuthorityOperation) -> None:
    """An exempt row carrying no base, tipo or cuota is reported, not filled from the gross.

    The remedy is the operator declaring the three facts, which for an exempt
    premium means the amount with a zero tipo and a zero cuota. Deriving them
    from the movement would put an undeclared base on a return.
    """
    assert _reasons(_exempt_premium(declare_substrate=False), operation=operation) == [
        LedgerPreflightIssueReason.MISSING_TAXABLE_BASE,
        LedgerPreflightIssueReason.MISSING_IVA_AMOUNT,
        LedgerPreflightIssueReason.MISSING_IVA_RATE,
    ]


def test_a_payment_outside_the_iva_taxable_event_owes_no_iva_substrate(*, operation: PinnedAuthorityOperation) -> None:
    """The RETA cuota recorded as outside the IVA taxable event is ready with no base, tipo or cuota.

    No IVA soportado arises on it and the registry's received-outside-scope
    projection gives its base no box on Modelo 303 or 390, so there is nothing
    to ask for: asking would make the person type the payment as a base
    imponible it is not.
    """
    assert _reasons(_reta_quota(declare_substrate=False), operation=operation) == []


def test_a_payment_outside_the_iva_taxable_event_stating_part_of_a_substrate_owes_the_rest_none(
    *, operation: PinnedAuthorityOperation
) -> None:
    """A row that states only a tipo is still outside the taxable event, so its base and cuota are not asked for.

    Its category gives its base no box on Modelo 303 or 390 whatever it
    states, so the missing base and cuota could reach no return.
    """
    row = _reta_quota(declare_substrate=False, iva_rate=Decimal("0"))

    assert _reasons(row, operation=operation) == []


@pytest.mark.parametrize("row_factory", [_reta_quota, _exempt_premium])
def test_a_deduction_claimed_on_a_cuota_less_row_is_reported(
    row_factory: _ZeroCuotaRowFactory,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Relaxing the requirement must not make the claim pass readiness."""
    assert _reasons(
        row_factory(
            deduction_fact_kind="domestic_current",
            deduction_provenance=_INVOICE_PROVENANCE,
        ),
        operation=operation,
    ) == [LedgerPreflightIssueReason.INADMISSIBLE_DEDUCTION_CLASSIFICATION]


def test_an_ordinary_taxable_purchase_holding_its_invoice_without_a_deduction_kind_is_named(
    *, operation: PinnedAuthorityOperation
) -> None:
    """Unlike a 0 % or exempt purchase, a taxable one needs its deduction kind, or its cuota is left out."""
    assert _reasons(preflight_transaction("taxable-purchase", booked_date=_BOOKED), operation=operation) == [
        LedgerPreflightIssueReason.MISSING_DEDUCTION_CLASSIFICATION
    ]


def test_an_ordinary_taxable_purchase_without_its_invoice_names_the_invoice(
    *, operation: PinnedAuthorityOperation
) -> None:
    """The calculation withholds its cuota for want of the invoice, so readiness says so."""
    row = preflight_transaction("taxable-purchase", booked_date=_BOOKED, purchase_invoice_evidence_id=None)

    assert _reasons(row, operation=operation) == [LedgerPreflightIssueReason.MISSING_DEDUCTION_INVOICE]
