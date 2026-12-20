"""A year with no imputation election runs under accrual, the rule the law states.

LIRPF art. 14.1.b and RIRPF art. 7.1 impute activity income and expense by accrual;
cash applies only to a year that elects it (art. 7.2). Every case runs the production
resolver against the published revision.

Worked income figures: 1.000,00 base + 210,00 IVA - 150,00 retencion = 1.060,00 banked.
Worked expense figures: 100,00 base + 21,00 IVA = 121,00 paid, 100,00 deductible.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.user_profile.tests.imputation_criterion_facts import conflicting_criterion_facts

from ....core.aggregation import BindingSourceKind
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.calculation_revision_sources import IMPUTATION_DEFAULT_SOURCE_REF_PREFIX
from ....domain.user_profile.values import UserProfileFact
from ...actividad_asset.history import ActivityAssetHistory
from ..renta_imputation import ActivityImputationCriterion, ImputationCriteria
from ..source_mesh import CalculationSourceProvenance, CalculationSourceResolution
from .ledger_source_mesh_support import m130_box, resolve_m130
from .test_renta_imputation_criterion import (
    BASE,
    CASH,
    CRITERION,
    DEVENGO,
    EARLIER,
    INCOME_0171,
    INCOME_M130_01,
    LATER,
    ZERO,
    declared,
    expense_ledger,
    in_year,
    issued,
    paid_invoice,
    renta_imputation_criterion_profile,
    resolve,
    unresolved_bindings,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_STRADDLING = (date(EARLIER, 12, 20), date(LATER, 1, 10))
_LEGAL_REFS = {"ley-35-2006:art-14", "rd-439-2007:art-7"}


def _defaults(resolution: CalculationSourceResolution) -> dict[int | None, CalculationSourceProvenance]:
    return {
        node.source_filing_year: node
        for node in resolution.provenance
        if (node.source_ref or "").startswith(IMPUTATION_DEFAULT_SOURCE_REF_PREFIX)
    }


@pytest.mark.parametrize(("year", "expected"), [(EARLIER, BASE), (LATER, ZERO)])
def test_a_january_payment_of_a_prior_year_invoice_is_income_of_the_year_it_accrued(
    operation: PinnedAuthorityOperation, year: int, expected: Decimal
) -> None:
    row, invoice = paid_invoice(*_STRADDLING, authority=operation)
    resolution = resolve(operation, (), rows=(row,), invoices=(invoice,), year=year)

    assert resolution.binding_values[INCOME_0171] == expected
    assert INCOME_0171 not in unresolved_bindings(resolution)


def test_the_first_quarter_leaves_out_a_january_payment_of_a_prior_year_invoice(
    operation: PinnedAuthorityOperation,
) -> None:
    row, invoice = paid_invoice(*_STRADDLING, authority=operation)
    facts = declared((LATER, DEVENGO))
    resolution = resolve(operation, facts, rows=(row,), invoices=(invoice,), year=LATER, modelo="130", period="1T")

    assert resolution.binding_values[INCOME_M130_01] == ZERO
    assert INCOME_M130_01 not in unresolved_bindings(resolution)
    assert set(_defaults(resolution)) == {EARLIER}


def test_the_default_is_stated_in_provenance_with_its_provisions(operation: PinnedAuthorityOperation) -> None:
    invoice = issued(date(LATER, 7, 10), authority=operation)
    resolution = resolve(operation, (), invoices=(invoice,), year=LATER, modelo="130", period="3T")

    assert resolution.binding_values[INCOME_M130_01] == BASE
    node = _defaults(resolution)[LATER]
    assert node.contributor_source_kind == "irpf_accrual_legal_default"
    assert {str(ref) for ref in node.legal_refs} == _LEGAL_REFS


@pytest.mark.parametrize("criterion", [DEVENGO, CASH])
def test_an_elected_year_is_never_stated_as_the_default(operation: PinnedAuthorityOperation, criterion: str) -> None:
    row, invoice = paid_invoice(date(LATER, 7, 10), date(LATER, 7, 20), authority=operation)
    resolution = resolve(operation, declared((LATER, criterion)), rows=(row,), invoices=(invoice,), year=LATER)

    assert resolution.binding_values[INCOME_0171] == BASE
    assert _defaults(resolution) == {}


def test_a_year_with_no_activity_states_no_default(operation: PinnedAuthorityOperation) -> None:
    assert _defaults(resolve(operation, (), year=LATER)) == {}


def test_an_elected_cash_year_imputes_by_payment(operation: PinnedAuthorityOperation) -> None:
    row, invoice = paid_invoice(date(LATER, 7, 10), date(LATER, 10, 20), authority=operation)
    quarters = {
        period: resolve(
            operation,
            declared((LATER, CASH)),
            rows=(row,),
            invoices=(invoice,),
            year=LATER,
            modelo="130",
            period=period,
        ).binding_values[INCOME_M130_01]
        for period in ("3T", "4T")
    }
    assert quarters == {"3T": ZERO, "4T": BASE}


def test_an_expense_paid_after_the_quarter_is_deducted_where_it_accrued(operation: PinnedAuthorityOperation) -> None:
    accrued = date(_HORIZON - 1, 4, 1)
    row, invoices = expense_ledger(accrued, accrued.replace(month=7, day=2), operation=operation)
    resolution = resolve_m130(
        ActivityAssetHistory(),
        "2T",
        rows=(row,),
        profile=renta_imputation_criterion_profile(operation, ()),
        invoices=invoices,
        operation=operation,
    )

    assert m130_box(resolution) == Decimal("100.00")
    assert "unresolved_binding" not in {item.reason for item in resolution.diagnostics}
    node = _defaults(resolution)[accrued.year]
    assert BindingSourceKind.LEDGER_RENTA_GASTOS_PAGO_FRACCIONADO_AGGREGATION.value in (node.source_ref or "")


def test_conflicting_statements_refuse_and_name_their_own_year(operation: PinnedAuthorityOperation) -> None:
    """Accrued in the conflicting year and paid in the next, the row waits on the earlier year, not the window's."""
    row, invoice = paid_invoice(*_STRADDLING, authority=operation)
    facts = (*conflicting_criterion_facts(EARLIER), *declared((LATER, DEVENGO)))
    resolution = resolve(operation, facts, rows=(row,), invoices=(invoice,), year=LATER, modelo="130", period="1T")

    (note,) = [
        item
        for item in resolution.diagnostics
        if item.reason == "unresolved_binding" and str(item.binding_id) == INCOME_M130_01
    ]
    assert note.fact is not None
    assert dict(note.fact.values)["ejercicio"] == str(EARLIER)
    assert _defaults(resolution) == {}


@pytest.mark.parametrize(
    "facts",
    [
        pytest.param(conflicting_criterion_facts(LATER), id="two-values"),
        pytest.param((UserProfileFact(path=CRITERION, value=CASH),), id="cash-with-no-ejercicio"),
        pytest.param(declared((EARLIER, CASH)), id="earlier-cash-still-binding"),
    ],
)
def test_the_default_never_overrides_a_statement(
    operation: PinnedAuthorityOperation, facts: tuple[UserProfileFact, ...]
) -> None:
    criteria = ImputationCriteria(facts=facts)

    assert criteria.usable(LATER, authority=operation) is None
    assert str(LATER) in (criteria.unsettled(LATER, authority=operation) or "")


def test_an_election_for_one_year_leaves_the_years_before_it_on_the_default(
    operation: PinnedAuthorityOperation,
) -> None:
    criteria = ImputationCriteria(facts=(in_year(CRITERION, DEVENGO, LATER),))

    assert criteria.declared(EARLIER) is None
    assert criteria.usable(EARLIER, authority=operation) is ActivityImputationCriterion.DEVENGO
