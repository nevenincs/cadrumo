"""The calendar judges every obligation against the operation it was given.

Leasing the bundled authority once per modelo per period made a calendar cost
about a thousand leases, each re-hashing the authority descriptor. The lease
counter observes the real lease entry point without replacing it.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import date
from types import CodeType, FrameType

import pytest

from ....domain.calculations.registry.applicability import (
    derive_modelo_applicability,
    iter_modelo_applicability_rules,
)
from ....domain.calculations.registry.authority import (
    IndexedRegistryAuthority,
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, latest_period_end
from ....domain.contribuyente.entity_type import EntityType
from ....domain.deadlines.models import (
    IrpfEstimationRegime,
    IrpfIncomeCategory,
    IVARegime,
    ModeloEnrollment,
    TaxpayerProfile,
)
from ..calendar import build_overview_calendar
from ..calendar_models import OverviewCalendarRange
from ..calendar_warnings import derive_gating_fields
from ..coverage import CoverageAdviceReason, build_obligation_coverage

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_RANGE = OverviewCalendarRange(from_date=date(_YEAR, 1, 1), to_date=date(_YEAR, 12, 31))
_TODAY = date(_YEAR, 4, 1)


def _lease_code() -> CodeType:
    wrapped = getattr(IndexedRegistryAuthority.operation, "__wrapped__", None)
    code = getattr(wrapped, "__code__", None)
    assert isinstance(code, CodeType), "the authority lease is no longer a generator context manager"
    return code


_LEASE_CODE = _lease_code()


def _autonomo() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
        # Stated so every held-off row carries the verdict the lease decides,
        # not a window an unanswered cadence question leaves undecided.
        enrollment=ModeloEnrollment(large_company=False),
    )


class _LeaseCount:
    def __init__(self) -> None:
        self.entries = 0

    @property
    def leases(self) -> int:
        # The lease is a generator context manager: opening it enters the
        # generator once and closing it resumes the generator once more.
        return self.entries // 2


@contextmanager
def _counting_leases() -> Generator[_LeaseCount]:
    """Count entries into the authority lease, observing calls without altering them."""
    count = _LeaseCount()
    previous = sys.getprofile()

    def observe(frame: FrameType, event: str, arg: object) -> None:
        del arg
        if event == "call" and frame.f_code is _LEASE_CODE:
            count.entries += 1

    sys.setprofile(observe)
    try:
        yield count
    finally:
        sys.setprofile(previous)


def _leases_during(action: Callable[[], object]) -> int:
    with _counting_leases() as count:
        action()
    return count.leases


def test_a_calendar_does_not_lease_the_authority_per_obligation(operation: PinnedAuthorityOperation) -> None:
    profile = _autonomo()
    leases = _leases_during(
        lambda: build_overview_calendar(profile, _RANGE, today=_TODAY, operation=operation, show_suppressed=True)
    )

    # Every applicability helper the calendar reaches takes the held operation.
    assert leases == 0, f"{leases} authority leases for one calendar"


def test_the_counter_detects_a_lease_per_applicability_decision(operation: PinnedAuthorityOperation) -> None:
    del operation  # scopes the profile's tax-id vocabulary; the decisions below deliberately take none
    profile = _autonomo()
    with bundled_indexed_authority().operation() as listing:
        modelos = tuple(sorted(rule.modelo for rule in iter_modelo_applicability_rules(operation=listing)))[:5]

    def decide_under_its_own_lease(modelo: str) -> None:
        with bundled_indexed_authority().operation() as fresh:
            derive_modelo_applicability(profile, modelo, reference_date=date(_TODAY.year, 12, 31), operation=fresh)

    leases = _leases_during(lambda: [decide_under_its_own_lease(modelo) for modelo in modelos])

    assert len(modelos) == 5
    assert leases >= len(modelos), "an unpinned decision must show up as its own lease"


def test_the_held_operation_decides_exactly_as_a_fresh_lease_does(operation: PinnedAuthorityOperation) -> None:
    profile = _autonomo()
    calendar = build_overview_calendar(profile, _RANGE, today=_TODAY, operation=operation, show_suppressed=True)
    decided = {entry.modelo for entry in calendar.entries} | {row.modelo for row in calendar.suppressed_entries}

    assert decided
    for modelo in sorted(decided):
        held = derive_modelo_applicability(profile, modelo, operation=operation, reference_date=latest_period_end())
        with bundled_indexed_authority().operation() as fresh:
            leased = derive_modelo_applicability(profile, modelo, reference_date=latest_period_end(), operation=fresh)
        assert held == leased, modelo
    for row in calendar.suppressed_entries:
        with bundled_indexed_authority().operation() as fresh:
            decided_alone = derive_modelo_applicability(
                profile, row.modelo, reference_date=latest_period_end(), operation=fresh
            )
        assert row.verdict == decided_alone.verdict
    # A window an unanswered fact leaves undecided is the calendar's input to
    # coverage, not something a fresh lease re-derives; it is passed through so
    # the comparison judges the lease alone.
    undetermined = {
        row.modelo for row in calendar.coverage.advised if row.reason is CoverageAdviceReason.APPLICABILITY_UNDETERMINED
    }
    assert calendar.coverage == build_obligation_coverage(
        profile,
        {entry.modelo for entry in calendar.entries} | set(calendar.coverage.surfaced),
        today=_TODAY,
        undetermined_modelos=undetermined,
        operation=operation,
    )


def test_the_rule_table_is_read_under_one_lease() -> None:
    """TEETH: resolving the applicability table must not lease the authority per modelo."""
    rules: list[object] = []

    def read_the_table() -> None:
        with bundled_indexed_authority().operation() as operation:
            rules.extend(iter_modelo_applicability_rules(operation=operation))

    leases = _leases_during(read_the_table)

    assert len(rules) > 1
    assert leases == 1


def test_a_held_operation_reads_the_rule_table_and_gating_keys_without_leasing(
    operation: PinnedAuthorityOperation,
) -> None:
    leases = _leases_during(
        lambda: (iter_modelo_applicability_rules(operation=operation), derive_gating_fields(operation=operation))
    )

    assert leases == 0
