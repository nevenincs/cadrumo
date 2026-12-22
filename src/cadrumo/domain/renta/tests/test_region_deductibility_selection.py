"""Territorial-regime region-scoped deductibility selection (region-Renta D1/D4).

These tests pin the region layer added to the Renta expense-deductibility surface:
the optional ``residence_ccaa`` axis on
:class:`~domain.renta.RentaDeductibilityContext` (D1) and the
:func:`~domain.renta.select_deductibility_profile` fail-closed selection (D4).
General expense deductibility is state base-imponible law and does not vary by
comunidad, so the override layer
(:func:`~domain.renta.resolve_region_category_profiles`) is provisioned empty;
the selection mechanism is exercised here with a SYNTHETIC override profile to
prove the wiring and the fail-closed refusal, never a real territorial-regime
figure.

See Also:
    :class:`~domain.contribuyente.CCAA`
        Closed ordinary-residence comunidad enum used as the selector key.
    :class:`~domain.categories.CategoryProfile`
        Deductibility profile selected from state law or a regional override.
    :func:`~application.aggregation.renta_ledger.aggregate_renta_ledger_expenses`
        Application aggregation caller that forwards the region axis into Renta.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.categories.spending_category import SpendingCategory

from ....core.i18n.translatable import Translatable as tr
from ....tests.aeat_literal_fixtures import RENTA_DEDUCIBILIDAD_CITATION_URL_FIXTURE
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.ccaa_catalogue import resolve_ccaa_catalogue
from ...categories.profile import CategoryProfile
from ...categories.proportionality import (
    CategoryCitation,
    CategoryCitationSource,
    ProportionalityKind,
    ProportionalityRule,
    parse_http_url,
)
from ...categories.proportionality_catalogue import require_proportionality_kind
from ...contribuyente.ccaa import CCAA
from ..ledger_expenses import RentaDeductibilityContext, resolve_region_category_profiles, select_deductibility_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_CATEGORY = SpendingCategory.from_registry("material_oficina")


def _citation() -> CategoryCitation:
    return CategoryCitation(
        source=CategoryCitationSource.MANUAL_RENTA,
        reference="Manual practico Renta 2025",
        locator="test",
        url=parse_http_url(RENTA_DEDUCIBILIDAD_CITATION_URL_FIXTURE),
        quote=tr("Texto de prueba para una regla de deducibilidad."),
        source_ref="aeat-renta-2025-manual-parte1",
        valid_from=date(2025, 1, 1),
        valid_to=date(2025, 12, 31),
    )


def _profile(kind: ProportionalityKind, *, fixed_pct: str | None = None) -> CategoryProfile:
    rule = ProportionalityRule(
        kind=kind,
        fixed_pct=Decimal(fixed_pct) if fixed_pct is not None else None,
        citations=(_citation(),),
        notes=tr("Regla de prueba para la seleccion territorial."),
    )
    return CategoryProfile(
        category=_CATEGORY,
        display_label=tr(f"Perfil de prueba {kind.value}"),
        proportionality=rule,
    )


_PROFILE_DATE = date(2025, 12, 31)


@pytest.fixture(scope="module", autouse=True)
def _governed_fact_scope() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


@pytest.fixture(scope="module")
def state_profile(_governed_fact_scope: PinnedAuthorityOperation) -> CategoryProfile:
    return _profile(
        require_proportionality_kind("full_deductible", effective_date=_PROFILE_DATE, authority=_governed_fact_scope)
    )


@pytest.fixture(scope="module")
def override_profile(_governed_fact_scope: PinnedAuthorityOperation) -> CategoryProfile:
    return _profile(
        require_proportionality_kind("fixed_percentage", effective_date=_PROFILE_DATE, authority=_governed_fact_scope),
        fixed_pct="0.50",
    )


def _context(residence_ccaa: CCAA | None) -> RentaDeductibilityContext:
    return RentaDeductibilityContext(profile_year=2025, residence_ccaa=residence_ccaa)


def test_residence_ccaa_defaults_to_none_and_accepts_a_member(_governed_fact_scope: PinnedAuthorityOperation) -> None:
    """The D1 axis is optional (default ``None``) and accepts a CCAA member."""
    assert RentaDeductibilityContext(profile_year=2025).residence_ccaa is None
    canarias = CCAA.from_registry(
        str(resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name("CANARIAS"))
    )
    assert _context(canarias).residence_ccaa == canarias


def test_override_layer_is_provisioned_but_empty(_governed_fact_scope: PinnedAuthorityOperation) -> None:
    """No SpendingCategory warrants a per-comunidad expense override today (D2-C)."""
    assert dict(resolve_region_category_profiles(2024, authority=_governed_fact_scope)) == {}
    assert dict(resolve_region_category_profiles(2025, authority=_governed_fact_scope)) == {}


def test_no_override_returns_state_profile_regardless_of_region(
    state_profile: CategoryProfile, _governed_fact_scope: PinnedAuthorityOperation
) -> None:
    """General expense deductibility is state law: no override -> state profile."""
    for residence in (
        None,
        CCAA.from_registry(
            str(
                resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name(
                    "MADRID"
                )
            )
        ),
        CCAA.from_registry(
            str(
                resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name(
                    "CANARIAS"
                )
            )
        ),
    ):
        selected = select_deductibility_profile(
            state_profile=state_profile,
            region_override_profiles={},
            context=_context(residence),
        )
        assert selected is state_profile


def test_override_with_undeclared_region_fails_closed(
    state_profile: CategoryProfile,
    override_profile: CategoryProfile,
    _governed_fact_scope: PinnedAuthorityOperation,
) -> None:
    """D4: an override exists for the category but ``residence_ccaa`` is None -> None."""
    selected = select_deductibility_profile(
        state_profile=state_profile,
        region_override_profiles={
            CCAA.from_registry(
                str(
                    resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name(
                        "CANARIAS"
                    )
                )
            ): override_profile
        },
        context=_context(None),
    )
    assert selected is None


def test_override_selected_when_residence_matches(
    state_profile: CategoryProfile,
    override_profile: CategoryProfile,
    _governed_fact_scope: PinnedAuthorityOperation,
) -> None:
    """A declared residence with an override for that comunidad selects the override."""
    selected = select_deductibility_profile(
        state_profile=state_profile,
        region_override_profiles={
            CCAA.from_registry(
                str(
                    resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name(
                        "CANARIAS"
                    )
                )
            ): override_profile
        },
        context=_context(
            CCAA.from_registry(
                str(
                    resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name(
                        "CANARIAS"
                    )
                )
            )
        ),
    )
    assert selected is override_profile


def test_override_for_other_region_falls_through_to_state(
    state_profile: CategoryProfile,
    override_profile: CategoryProfile,
    _governed_fact_scope: PinnedAuthorityOperation,
) -> None:
    """A residence outside the overridden comunidad gets state law, not the override."""
    selected = select_deductibility_profile(
        state_profile=state_profile,
        region_override_profiles={
            CCAA.from_registry(
                str(
                    resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name(
                        "CANARIAS"
                    )
                )
            ): override_profile
        },
        context=_context(
            CCAA.from_registry(
                str(
                    resolve_ccaa_catalogue(effective_date=None, authority=_governed_fact_scope).require_member_name(
                        "MADRID"
                    )
                )
            )
        ),
    )
    assert selected is state_profile
