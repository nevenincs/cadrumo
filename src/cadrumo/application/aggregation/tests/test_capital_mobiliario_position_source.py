"""A saver's interest and dividends reach their boxes through the real resolver and the published Modelo 100.

The oracles are hand-worked at the 19 per cent rate RIRPF art. 90.1 applies to the
full consideration (art. 93.1). A payer feeding one occurrence has its withholding
read off its record; the gross is the taxpayer's share of the net cash plus that
withholding. Each refusal leaves the boxes it affects open with a blocking note
that names the payer by the name the position states.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.binding_targets import sole_bound_casilla
from ....domain.calculations.registry.capital_mobiliario_position_bindings import (
    capital_mobiliario_position_bindings,
)
from ....domain.calculations.registry.tests.authored_editions import supported_exercises_with_projection
from ....domain.contribuyente.posicion_facts import POSICION_SECTION
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.modelos.profile_read_fingerprint import ProfileReadScope
from ....domain.transactions.enums import TransactionDirection
from ...user_profile.profile_read_recorder import recording_profile_reads
from ..source_mesh import CalculationSourceResolution
from .capital_mobiliario_position_support import (
    BROKER_PAYER,
    DEPOSIT,
    DEPOSIT_PAYER,
    DEPOSIT_POSITION,
    DIVIDENDS,
    EXPENSES,
    INTEREST,
    SHARES,
    YEAR,
    SavingsPosition,
    linked_row,
    payer_record,
    position_facts,
    resolve_savings,
    savings_boxes,
)
from .ledger_source_mesh_support import cash_criterion_profile, m100_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _notes(resolution: CalculationSourceResolution) -> dict[str, set[CalculationNoteSentence]]:
    notes: dict[str, set[CalculationNoteSentence]] = {}
    for item in resolution.diagnostics:
        assert item.reason == "unresolved_binding"
        assert item.fact is not None
        notes.setdefault(str(item.casilla_id), set()).add(item.fact.sentence)
    return notes


def _note_values(resolution: CalculationSourceResolution) -> set[tuple[tuple[str, str], ...]]:
    return {item.fact.values for item in resolution.diagnostics if item.fact is not None}


@pytest.mark.parametrize("year", supported_exercises_with_projection("100"))
def test_every_supported_year_binds_interest_dividends_and_expenses(year: int) -> None:
    revision = m100_revision(year)

    bound = {
        str(sole_bound_casilla(revision, binding.id)): provider.quantity.value
        for binding, provider in capital_mobiliario_position_bindings(revision)
        if provider.dictionary_field is None
    }

    assert bound == {INTEREST: "gross", DIVIDENDS: "gross", EXPENSES: "expenses"}


def test_no_linked_row_is_a_proven_zero_in_every_box(_pinned_authority: PinnedAuthorityOperation) -> None:
    resolution = resolve_savings((), operation=_pinned_authority)

    assert savings_boxes(resolution) == {INTEREST: Decimal(0), DIVIDENDS: Decimal(0), EXPENSES: Decimal(0)}
    assert resolution.unresolved_binding_ids == ()
    assert resolution.diagnostics == ()


def test_deposit_interest_rebuilds_the_gross_from_the_certified_withholding(
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    rows = (linked_row("i1", DEPOSIT, "intereses", "200.00"), linked_row("i2", DEPOSIT, "intereses", "124.00"))

    resolution = resolve_savings(
        rows, records=(payer_record(DEPOSIT_PAYER, integro="400.00", retencion="76.00"),), operation=_pinned_authority
    )

    assert savings_boxes(resolution) == {INTEREST: Decimal("400.00"), DIVIDENDS: Decimal(0), EXPENSES: Decimal(0)}
    assert resolution.unresolved_binding_ids == ()
    assert set(resolution.source_transaction_ids) == {str(row.transaction_id) for row in rows}


def test_cent_interest_keeps_the_certified_cents(_pinned_authority: PinnedAuthorityOperation) -> None:
    rows = (linked_row("i1", DEPOSIT, "intereses", "29.97"),)

    resolution = resolve_savings(
        rows, records=(payer_record(DEPOSIT_PAYER, integro="37.00", retencion="7.03"),), operation=_pinned_authority
    )

    assert savings_boxes(resolution)[INTEREST] == Decimal("37.00")


def test_dividends_with_custody_expense_fill_the_dividend_and_expense_boxes(
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    rows = (
        linked_row("d1", SHARES, "dividendos", "1216.62"),
        linked_row("g1", SHARES, "gasto_administracion_deposito", "90.00", direction=TransactionDirection.OUTGOING),
    )

    resolution = resolve_savings(
        rows, records=(payer_record(BROKER_PAYER, integro="1502.00", retencion="285.38"),), operation=_pinned_authority
    )

    assert savings_boxes(resolution) == {
        INTEREST: Decimal(0),
        DIVIDENDS: Decimal("1502.00"),
        EXPENSES: Decimal("90.00"),
    }


def test_one_payer_on_two_positions_splits_by_the_governed_rate(_pinned_authority: PinnedAuthorityOperation) -> None:
    positions = {
        DEPOSIT: DEPOSIT_POSITION,
        SHARES: SavingsPosition("valores_negociables", DEPOSIT_PAYER, "Banco Sintetico"),
    }
    rows = (linked_row("i1", DEPOSIT, "intereses", "324.00"), linked_row("d1", SHARES, "dividendos", "810.00"))

    resolution = resolve_savings(
        rows,
        positions=positions,
        records=(payer_record(DEPOSIT_PAYER, integro="1400.00", retencion="266.00"),),
        operation=_pinned_authority,
    )

    assert savings_boxes(resolution) == {
        INTEREST: Decimal("400.00"),
        DIVIDENDS: Decimal("1000.00"),
        EXPENSES: Decimal(0),
    }


def test_a_half_share_takes_half_the_cash_and_half_the_expense(_pinned_authority: PinnedAuthorityOperation) -> None:
    positions = {SHARES: SavingsPosition("valores_negociables", BROKER_PAYER, "Broker Sintetico", share="50")}
    rows = (
        linked_row("d1", SHARES, "dividendos", "1620.00"),
        linked_row("g1", SHARES, "gasto_administracion_deposito", "30.00", direction=TransactionDirection.OUTGOING),
    )

    resolution = resolve_savings(
        rows,
        positions=positions,
        records=(payer_record(BROKER_PAYER, integro="1000.00", retencion="190.00"),),
        operation=_pinned_authority,
    )

    assert savings_boxes(resolution) == {
        INTEREST: Decimal(0),
        DIVIDENDS: Decimal("1000.00"),
        EXPENSES: Decimal("15.00"),
    }


def test_an_attested_absence_takes_the_net_cash_as_gross(_pinned_authority: PinnedAuthorityOperation) -> None:
    resolution = resolve_savings(
        (linked_row("i1", DEPOSIT, "intereses", "12.40"),), attested=True, operation=_pinned_authority
    )

    assert savings_boxes(resolution)[INTEREST] == Decimal("12.40")
    assert resolution.unresolved_binding_ids == ()


def test_rows_without_payer_evidence_leave_their_box_open(_pinned_authority: PinnedAuthorityOperation) -> None:
    resolution = resolve_savings((linked_row("i1", DEPOSIT, "intereses", "324.00"),), operation=_pinned_authority)

    boxes = savings_boxes(resolution)
    assert boxes[INTEREST] is None
    assert boxes[DIVIDENDS] == Decimal(0)
    assert _notes(resolution)[INTEREST] == {CalculationNoteSentence.CAPITAL_MOBILIARIO_PAYER_EVIDENCE_MISSING}
    assert EXPENSES in _notes(resolution)
    assert (("payer", "Banco Sintetico"),) in _note_values(resolution)


def test_a_certificate_that_disagrees_with_the_rows_names_both_figures(
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    resolution = resolve_savings(
        (linked_row("i1", DEPOSIT, "intereses", "324.00"),),
        records=(payer_record(DEPOSIT_PAYER, integro="410.00", retencion="76.00"),),
        operation=_pinned_authority,
    )

    assert savings_boxes(resolution)[INTEREST] is None
    assert _notes(resolution)[INTEREST] == {CalculationNoteSentence.CAPITAL_MOBILIARIO_PAYER_CHECK_MISMATCH}
    assert (("amount", "400.00"), ("compared_amount", "410.00"), ("payer", "Banco Sintetico")) in _note_values(
        resolution
    )


def test_a_foreign_position_is_not_computed(_pinned_authority: PinnedAuthorityOperation) -> None:
    positions = {DEPOSIT: SavingsPosition("deposito", DEPOSIT_PAYER, "Banco Sintetico", country="PT")}

    resolution = resolve_savings(
        (linked_row("i1", DEPOSIT, "intereses", "324.00"),),
        positions=positions,
        attested=True,
        operation=_pinned_authority,
    )

    assert savings_boxes(resolution)[INTEREST] is None
    assert _notes(resolution)[INTEREST] == {CalculationNoteSentence.CAPITAL_MOBILIARIO_FOREIGN_SOURCE}


def test_a_row_dated_before_the_position_is_held_leaves_every_box_open(
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    positions = {DEPOSIT: SavingsPosition("deposito", DEPOSIT_PAYER, "Banco Sintetico", since=date(YEAR, 9, 1))}

    resolution = resolve_savings(
        (linked_row("i1", DEPOSIT, "intereses", "324.00"),),
        positions=positions,
        attested=True,
        operation=_pinned_authority,
    )

    assert set(savings_boxes(resolution).values()) == {None}
    assert {sentence for notes in _notes(resolution).values() for sentence in notes} == {
        CalculationNoteSentence.CAPITAL_MOBILIARIO_POSITION_NOT_HELD
    }


def test_a_custody_expense_on_a_deposit_is_not_readable(_pinned_authority: PinnedAuthorityOperation) -> None:
    resolution = resolve_savings(
        (linked_row("g1", DEPOSIT, "gasto_administracion_deposito", "9.00", direction=TransactionDirection.OUTGOING),),
        attested=True,
        operation=_pinned_authority,
    )

    assert savings_boxes(resolution)[INTEREST] is None
    assert _notes(resolution)[INTEREST] == {CalculationNoteSentence.CAPITAL_MOBILIARIO_ROW_NOT_READABLE}


def test_a_payer_record_no_linked_row_shows_leaves_every_box_open(_pinned_authority: PinnedAuthorityOperation) -> None:
    resolution = resolve_savings(
        (), records=(payer_record(DEPOSIT_PAYER, integro="400.00", retencion="76.00"),), operation=_pinned_authority
    )

    assert set(savings_boxes(resolution).values()) == {None}
    assert {sentence for notes in _notes(resolution).values() for sentence in notes} == {
        CalculationNoteSentence.CAPITAL_MOBILIARIO_PAYER_WITHOUT_ROWS
    }


def test_income_in_kind_leaves_its_payers_box_open(_pinned_authority: PinnedAuthorityOperation) -> None:
    resolution = resolve_savings(
        (linked_row("i1", DEPOSIT, "intereses", "324.00"),),
        records=(payer_record(DEPOSIT_PAYER, integro="400.00", retencion="76.00", especie="50.00"),),
        operation=_pinned_authority,
    )

    assert savings_boxes(resolution)[INTEREST] is None
    assert _notes(resolution)[INTEREST] == {CalculationNoteSentence.CAPITAL_MOBILIARIO_INCOME_IN_KIND}


def test_reading_the_positions_records_their_section_and_not_the_whole_profile(
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    with recording_profile_reads() as recorder:
        resolve_savings((), operation=_pinned_authority)
    facts = cash_criterion_profile(YEAR, extra_facts=position_facts({DEPOSIT: DEPOSIT_POSITION})).record.facts

    prefixes = {entry.selector for entry in recorder.entries(facts) if entry.scope is ProfileReadScope.PREFIX}

    assert f"{POSICION_SECTION}." in prefixes
    assert "" not in prefixes
