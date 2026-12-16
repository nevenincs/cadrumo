"""Tests for Art. 61 LIRPF custodia compartida prorrata 50 % axis.

Covers:
- DescendantInfo.custodia_compartida field: default False, accepted True
- RentaFamilyProfile.minimo_prorrata_factor per-descendant factor
- DescendantInfo roundtrip via facts with custodia_compartida=True
- parse_descendiente_flag CUSTODIA= key acceptance
- Two-progenitor scenario: each gets 50 % of the mínimo
- Anti-tautology: without custodia_compartida, full mínimo applies
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource

from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..descendant import DescendantInfo
from ..descendant_facts import (
    descendant_facts_from_list,
    descendant_list_from_facts,
    parse_descendiente_flag,
)
from ..family_fact_context import FamilyFactResolutionContext
from ..family_profile import RentaFamilyProfile
from .registry_thresholds import (
    registry_birth_order_amounts,
    registry_menor_tres_supplement,
    registry_thresholds,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


FILING_YEAR = filing_year_envelope().horizon
_CONTEXT = FamilyFactResolutionContext(
    PublishedGovernedFactSource(),
    date(FILING_YEAR, 12, 31),
    date(FILING_YEAR, 12, 31),
)

# Art. 58 amounts read from the registry, never restated as Python literals
# (`aeat-registry-authority-flow`).
_MINIMO_1 = registry_birth_order_amounts(FILING_YEAR)[0]
_MENOR_TRES = registry_menor_tres_supplement(FILING_YEAR)
_THRESHOLDS = registry_thresholds(FILING_YEAR)
_CUSTODIA_FACT_KEY = "renta_family.descendiente.0.custodia_compartida"


def _custodia_field_cases() -> tuple[tuple[str, DescendantInfo, bool], ...]:
    return (
        ("default", DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15)), False),
        ("explicit-true", DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=True), True),
    )


def _custodia_count_cases() -> tuple[tuple[str, tuple[DescendantInfo, ...], int], ...]:
    return (
        ("no-descendants", (), 0),
        ("none-flagged", (DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=False),), 0),
        ("one-eligible", (DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=True),), 1),
        ("ineligible", (DescendantInfo(birth_date=date(FILING_YEAR - 26, 1, 1), custodia_compartida=True),), 0),
    )


def _prorrata_factor_cases() -> tuple[tuple[str, DescendantInfo, Decimal], ...]:
    return (
        (
            "custodia-eligible",
            DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=True),
            Decimal("0.5"),
        ),
        (
            "no-custodia",
            DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=False),
            Decimal("1"),
        ),
        (
            "ineligible-custodia",
            DescendantInfo(birth_date=date(FILING_YEAR - 26, 1, 1), custodia_compartida=True),
            Decimal("1"),
        ),
    )


_PARSE_CUSTODIA_CASES = (
    ("true", f"NACIMIENTO={date(FILING_YEAR - 4, 3, 15).isoformat()},CUSTODIA=true", True),
    ("false", f"NACIMIENTO={date(FILING_YEAR - 4, 3, 15).isoformat()},CUSTODIA=false", False),
    ("absent", f"NACIMIENTO={date(FILING_YEAR - 4, 3, 15).isoformat()}", False),
    ("si", f"NACIMIENTO={date(FILING_YEAR - 4, 3, 15).isoformat()},CUSTODIA=si", True),
)


# ---------------------------------------------------------------------------
# DescendantInfo.custodia_compartida field
# ---------------------------------------------------------------------------


def test_custodia_compartida_field_cases() -> None:
    for case_id, descendant, expected in _custodia_field_cases():
        assert descendant.custodia_compartida is expected, case_id


# ---------------------------------------------------------------------------
# RentaFamilyProfile.minimo_prorrata_factor
# ---------------------------------------------------------------------------


def test_prorrata_factor_cases() -> None:
    for case_id, descendant, expected in _prorrata_factor_cases():
        p = RentaFamilyProfile(descendientes=(descendant,))
        assert (
            p.minimo_prorrata_factor(descendant, FILING_YEAR, thresholds=_THRESHOLDS, context=_CONTEXT) == expected
        ), case_id


# ---------------------------------------------------------------------------
# Two-progenitor scenario — each gets 50 % of mínimo primer hijo
# ---------------------------------------------------------------------------


def _mínimo_primer_hijo_with_prorrata(family: RentaFamilyProfile, filing_year: int) -> Decimal:
    """Compute mínimo primer hijo applying Art. 61 prorrata.

    Each eligible descendant contributes _MINIMO_1 (full year) multiplied by
    the per-descendant prorrata factor (0.5 when custodia compartida).
    """
    eligible = [
        d for d in family.descendientes if d.is_eligible_ordinary(filing_year, thresholds=_THRESHOLDS, context=_CONTEXT)
    ]
    if not eligible:
        return Decimal("0")
    first = eligible[0]
    prorrata = family.minimo_prorrata_factor(first, filing_year, thresholds=_THRESHOLDS, context=_CONTEXT)
    return _MINIMO_1 * prorrata


def test_two_progenitors_each_get_50_pct_minimo() -> None:
    """Art. 61 LIRPF: shared custody → each progenitor claims 50 % of the mínimo.

    Expected: each progenitor profile has 1 eligible custodia child and each
    receives €1,200 (50 % of €2,400) as their mínimo primer hijo contribution.
    """
    # Progenitor A (the child lives with both; custodia_compartida=True)
    child_a = DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=True)
    family_a = RentaFamilyProfile(descendientes=(child_a,))

    # Progenitor B — same child, same flag
    child_b = DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=True)
    family_b = RentaFamilyProfile(descendientes=(child_b,))

    minimo_a = _mínimo_primer_hijo_with_prorrata(family_a, FILING_YEAR)
    minimo_b = _mínimo_primer_hijo_with_prorrata(family_b, FILING_YEAR)

    assert minimo_a == _MINIMO_1 * Decimal("0.5")  # €1,200
    assert minimo_b == _MINIMO_1 * Decimal("0.5")  # €1,200
    # Combined equals full mínimo — no double-dip, no shortfall.
    assert minimo_a + minimo_b == _MINIMO_1


# Anti-tautology: without custodia_compartida, full mínimo applies.
def test_antitautology_without_custodia_full_minimo() -> None:
    """Without custodia_compartida=True the prorrata factor is 1 (full mínimo)."""
    child = DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=False)
    family = RentaFamilyProfile(descendientes=(child,))
    minimo = _mínimo_primer_hijo_with_prorrata(family, FILING_YEAR)
    assert minimo == _MINIMO_1  # €2,400, not €1,200


# ---------------------------------------------------------------------------
# Advisory
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# DescendantInfo facts roundtrip with custodia_compartida
# ---------------------------------------------------------------------------


class TestCustodiaCompartidaRoundtrip:
    def test_cases(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        d = DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=True)
        facts = dict(descendant_facts_from_list((d,), authority=governed_fact_scope))
        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert len(reloaded) == 1
        assert reloaded[0].custodia_compartida is True

        # When False, no fact key is written (the absent key defaults to False on reload).
        d = DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=False)
        facts = dict(descendant_facts_from_list((d,), authority=governed_fact_scope))
        assert _CUSTODIA_FACT_KEY not in facts

        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert reloaded[0].custodia_compartida is False

        d = DescendantInfo(birth_date=date(FILING_YEAR - 4, 3, 15), custodia_compartida=True)
        facts = dict(descendant_facts_from_list((d,), authority=governed_fact_scope))
        facts.pop(_CUSTODIA_FACT_KEY)
        reloaded = descendant_list_from_facts(facts, authority=governed_fact_scope)
        assert reloaded[0].custodia_compartida is False


# ---------------------------------------------------------------------------
# parse_descendiente_flag: CUSTODIA= key
# ---------------------------------------------------------------------------


class TestParseDescendienteFlagCustodia:
    def test_cases(self, governed_fact_scope: PinnedAuthorityOperation) -> None:
        for case_id, raw, expected in _PARSE_CUSTODIA_CASES:
            d = parse_descendiente_flag(raw, authority=governed_fact_scope)
            assert d.custodia_compartida is expected, case_id
