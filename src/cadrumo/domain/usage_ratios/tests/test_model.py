"""Unit tests for :class:`cadrumo.domain.usage_ratios.UsageRatioProfile` and the
:func:`cadrumo.domain.usage_ratios.resolve_user_ratio` helper.

Covers strict bound checks, eligibility enforcement, frozen-attribute
semantics, the non-mutating builder methods, and the canonical key ordering
that keeps the persisted envelope diff-free across re-saves.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, cast

import pytest
from pydantic import ValidationError

from cadrumo.core.errors.hierarchy import InternalInvariantError
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.errors import RegistryValidationError

from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ...categories.proportionality import ProportionalityKind
from ...categories.registry import resolve_category_profiles
from ...categories.spending_category import SpendingCategory
from ..errors import UsageRatioValidationError
from ..model import (
    UsageRatioProfile,
    UsageRatioReference,
    create_usage_ratio_profile,
    eligible_usage_ratio_categories,
    load_usage_ratio_profile_json,
    resolve_user_ratio,
    validate_usage_ratio_profile,
    validate_usage_ratio_reference,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_empty_profile_round_trips_json(operation: PinnedAuthorityOperation) -> None:
    """An empty profile survives JSON round-trip unchanged under explicit authority."""
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(authority=operation)
        reloaded = load_usage_ratio_profile_json(profile.model_dump_json(), authority=operation)
    assert reloaded == profile
    assert reloaded.ratios == {}


def test_single_ratio_round_trips(operation: PinnedAuthorityOperation) -> None:
    """A profile with one ratio survives JSON round-trip byte-for-byte."""
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21")},
        )
        reloaded = load_usage_ratio_profile_json(profile.model_dump_json(), authority=operation)
    assert reloaded == profile
    assert reloaded.ratios[SpendingCategory.from_registry("suministros_home_office_luz")] == Decimal("0.21")


@pytest.mark.parametrize(
    ("ratio", "message"),
    (
        (Decimal("-0.1"), r"must be in \[0, 1\]"),
        (Decimal("1.5"), r"must be in \[0, 1\]"),
        (Decimal("NaN"), r"finite number"),
        (Decimal("Infinity"), r"finite number"),
        (Decimal("-Infinity"), r"finite number"),
    ),
)
def test_invalid_ratio_values_rejected(
    ratio: Decimal,
    message: str,
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation(), pytest.raises(ValidationError, match=message):
        create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("suministros_home_office_luz"): ratio},
        )


def test_unknown_category_key_rejected_from_json(operation: PinnedAuthorityOperation) -> None:
    """JSON payloads naming a non-enum category fail governed validation."""
    with outside_governed_fact_validation(), pytest.raises(RegistryValidationError, match=r"is not declared"):
        load_usage_ratio_profile_json('{"ratios": {"telefonia_turbo": "0.5"}}', authority=operation)


def test_ineligible_category_rejected(operation: PinnedAuthorityOperation) -> None:
    """Categories without a USAGE_RATIO_* kind cannot be persisted."""
    with (
        outside_governed_fact_validation(),
        pytest.raises(UsageRatioValidationError, match=r"material_oficina|ineligible|USAGE_RATIO") as excinfo,
    ):
        create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("material_oficina"): Decimal("0.5")},
        )
    assert "material_oficina" in str(excinfo.value)


def test_frozen_attribute_reassignment_rejected() -> None:
    """``frozen=True`` blocks attribute rebinding on the profile."""
    with outside_governed_fact_validation():
        profile = UsageRatioProfile()
    with pytest.raises(ValidationError, match=r"frozen"):
        profile.ratios = {SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.5")}


def test_ratios_mapping_item_assignment_rejected(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21")},
        )
    ratios = cast(Any, profile.ratios)
    with pytest.raises(TypeError):
        ratios[SpendingCategory.from_registry("suministros_home_office_luz")] = Decimal("0.50")


def test_with_ratio_returns_new_profile(operation: PinnedAuthorityOperation) -> None:
    """``with_ratio`` is non-mutating and reuses validated eligibility without ambient scope."""
    with outside_governed_fact_validation():
        original = create_usage_ratio_profile(authority=operation)
        updated = original.with_ratio(SpendingCategory.from_registry("suministros_home_office_luz"), Decimal("0.21"))
    assert original.ratios == {}
    assert updated.ratios == {SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21")}
    assert updated is not original


def test_unvalidated_with_ratio_without_authority_fails_closed() -> None:
    """An unvalidated profile without ambient scope refuses ``with_ratio``."""
    with outside_governed_fact_validation():
        unvalidated = UsageRatioProfile()
        with pytest.raises(InternalInvariantError, match="governed-fact"):
            unvalidated.with_ratio(SpendingCategory.from_registry("suministros_home_office_luz"), Decimal("0.21"))


def test_validate_usage_ratio_profile_is_idempotent(operation: PinnedAuthorityOperation) -> None:
    """Explicit validation returns the validated profile and works outside ambient scope."""
    with outside_governed_fact_validation():
        created = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21")},
        )
        validated = validate_usage_ratio_profile(created, authority=operation)
    assert validated is created


def test_without_ratio_is_noop_on_unset(operation: PinnedAuthorityOperation) -> None:
    """Removing an unset category is a no-op."""
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21")},
        )
        result = profile.without_ratio(SpendingCategory.from_registry("arrendamiento_vivienda_afecto"))
    assert result == profile


def test_resolve_user_ratio_returns_set_or_none(operation: PinnedAuthorityOperation) -> None:
    """``resolve_user_ratio`` returns a ``Decimal`` for set keys, ``None`` otherwise."""
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21")},
        )
    assert resolve_user_ratio(profile, SpendingCategory.from_registry("suministros_home_office_luz")) == Decimal("0.21")
    assert resolve_user_ratio(profile, SpendingCategory.from_registry("suministros_home_office_agua")) is None


def test_eligible_categories_are_exactly_the_usage_ratio_rows(operation: PinnedAuthorityOperation) -> None:
    """``ELIGIBLE_USAGE_RATIO_CATEGORIES`` must track the registry verbatim.

    The eligibility set is derived from the pinned operation's
    ``resolve_category_profiles(horizon, operation=operation)`` projection. This test
    re-derives it from the registry using the same predicate
    and asserts equality, so a kind-table edit in the registry (adding or
    removing a ``USAGE_RATIO_*`` category) cannot silently drift from what the
    usage-ratio feature accepts. The count pin (eight) is a secondary
    guardrail that makes accidental additions visible in diffs.
    """
    derived_from_registry = frozenset(
        category
        for category, profile in resolve_category_profiles(filing_year_envelope().horizon, operation=operation).items()
        if profile.proportionality.kind
        in {
            ProportionalityKind.from_registry(
                "usage_ratio_home_area",
                is_usage_ratio=True,
                is_full_deductible=False,
                is_statutory_cap=False,
                requires_fixed_pct=False,
                is_non_deductible=False,
                requires_exclusive_use=False,
            ),
            ProportionalityKind.from_registry(
                "usage_ratio_personal",
                is_usage_ratio=True,
                is_full_deductible=False,
                is_statutory_cap=False,
                requires_fixed_pct=False,
                is_non_deductible=False,
                requires_exclusive_use=True,
            ),
        }
    )
    eligible = eligible_usage_ratio_categories(operation)
    assert derived_from_registry == eligible
    assert len(eligible) == 8


def test_an_undeclared_usage_ratio_resolves_to_nothing(operation: PinnedAuthorityOperation) -> None:
    """Reference example of the deductibility-compute consumer pattern.

    LIRPF art. 30.2.5.b fixes the deductible share of a suministro as the
    statutory 30 per cent applied to "la proporción existente entre los metros
    cuadrados de la vivienda destinados a la actividad respecto a su superficie
    total". The article supplies the first factor and nothing supplies the
    second: it is a measurement of one dwelling, which is why the sentence ends
    inviting proof of a different figure rather than naming a fallback. An
    undeclared proportion therefore resolves to nothing and the deduction is
    ineligible until the operator declares one.
    """
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21")},
        )

    assert resolve_user_ratio(profile, SpendingCategory.from_registry("suministros_home_office_luz")) == Decimal("0.21")
    assert resolve_user_ratio(profile, SpendingCategory.from_registry("suministros_home_office_agua")) is None
    assert resolve_user_ratio(profile, SpendingCategory.from_registry("arrendamiento_vivienda_afecto")) is None


def test_resolve_user_ratio_on_ineligible_category_returns_none(operation: PinnedAuthorityOperation) -> None:
    """Compute may look up any category; ineligible ones return ``None``
    gracefully rather than raise — the caller then applies non-``USAGE_RATIO``
    semantics without special-casing.
    """
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(authority=operation)
    assert resolve_user_ratio(profile, SpendingCategory.from_registry("material_oficina")) is None


def test_saved_profile_has_canonical_key_order(operation: PinnedAuthorityOperation) -> None:
    """Two equal profiles serialise to identical bytes regardless of the
    order in which ratios were added — preventing spurious diffs when operator's
    persisted usage-ratio envelope is git-tracked."""
    with outside_governed_fact_validation():
        forward = create_usage_ratio_profile(
            authority=operation,
            ratios={
                SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21"),
                SpendingCategory.from_registry("suministros_home_office_agua"): Decimal("0.21"),
                SpendingCategory.from_registry("arrendamiento_vivienda_afecto"): Decimal("0.6"),
            },
        )
        reverse = create_usage_ratio_profile(
            authority=operation,
            ratios={
                SpendingCategory.from_registry("arrendamiento_vivienda_afecto"): Decimal("0.6"),
                SpendingCategory.from_registry("suministros_home_office_agua"): Decimal("0.21"),
                SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.21"),
            },
        )
    assert forward.model_dump_json() == reverse.model_dump_json()
    # And the canonical order is lexicographic by category value:
    keys_in_payload = list(forward.ratios)
    assert keys_in_payload == sorted(keys_in_payload, key=lambda c: c.value)


def test_validate_usage_ratio_reference_accepts_configured_category_key(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("arrendamiento_vivienda_afecto"): Decimal("0.60")},
        )

        reference = validate_usage_ratio_reference(
            profile,
            category_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
            usage_ratio_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
            year=filing_year_envelope().horizon,
            operation=operation,
            business_pct=Decimal("0.60"),
        )

    assert isinstance(reference, UsageRatioReference)
    assert reference.category == SpendingCategory.from_registry("arrendamiento_vivienda_afecto")
    assert reference.ratio == Decimal("0.60")


def test_validate_usage_ratio_reference_rejects_alias_or_unknown_key(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(authority=operation)

        with pytest.raises(UsageRatioValidationError, match="concrete eligible spending category"):
            validate_usage_ratio_reference(
                profile,
                category_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
                usage_ratio_id="home_office_area",
                year=filing_year_envelope().horizon,
                operation=operation,
            )


def test_validate_usage_ratio_reference_rejects_category_mismatch(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={
                SpendingCategory.from_registry("arrendamiento_vivienda_afecto"): Decimal("0.60"),
                SpendingCategory.from_registry("suministros_home_office_luz"): Decimal("0.30"),
            },
        )

        with pytest.raises(UsageRatioValidationError, match="must match"):
            validate_usage_ratio_reference(
                profile,
                category_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
                usage_ratio_id=SpendingCategory.from_registry("suministros_home_office_luz").value,
                year=filing_year_envelope().horizon,
                operation=operation,
            )


def test_validate_usage_ratio_reference_rejects_unconfigured_active_bucket_entry(
    operation: PinnedAuthorityOperation,
) -> None:
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(authority=operation)

        with pytest.raises(UsageRatioValidationError, match="not configured"):
            validate_usage_ratio_reference(
                profile,
                category_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
                usage_ratio_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
                year=filing_year_envelope().horizon,
                operation=operation,
            )


def test_validate_usage_ratio_reference_rejects_business_pct_drift(operation: PinnedAuthorityOperation) -> None:
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(
            authority=operation,
            ratios={SpendingCategory.from_registry("arrendamiento_vivienda_afecto"): Decimal("0.60")},
        )

        with pytest.raises(UsageRatioValidationError, match="does not match"):
            validate_usage_ratio_reference(
                profile,
                category_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
                usage_ratio_id=SpendingCategory.from_registry("arrendamiento_vivienda_afecto").value,
                year=filing_year_envelope().horizon,
                operation=operation,
                business_pct=Decimal("0.50"),
            )


def test_eligible_usage_ratio_categories_uses_explicit_authority_and_rejects_none() -> None:
    """Explicit-authority eligibility requires an explicit authority and rejects ``None``."""
    with (
        outside_governed_fact_validation(),
        pytest.raises(InternalInvariantError, match="explicit"),
    ):
        eligible_usage_ratio_categories(cast(Any, None))


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_home_office_row_carries_the_degree_of_use_its_irpf_ratio_is_derived_from(
    operation: PinnedAuthorityOperation,
    year: int,
) -> None:
    """DISCRIMINATING. The row holds 0.40 of use; the profile holds 0.40 x 0.30 for IRPF.

    The row share is what IVA deducts, so it carries no IRPF factor; the
    reference still binds the two facts through the category's IRPF rule.
    """
    luz = SpendingCategory.from_registry("suministros_home_office_luz")
    with outside_governed_fact_validation():
        profile = create_usage_ratio_profile(authority=operation, ratios={luz: Decimal("0.120")})

        reference = validate_usage_ratio_reference(
            profile,
            category_id=luz.value,
            usage_ratio_id=luz.value,
            business_pct=Decimal("0.40"),
            year=year,
            operation=operation,
        )

        assert reference.ratio == Decimal("0.120")
        with pytest.raises(UsageRatioValidationError, match="does not match"):
            validate_usage_ratio_reference(
                profile,
                category_id=luz.value,
                usage_ratio_id=luz.value,
                business_pct=Decimal("0.120"),
                year=year,
                operation=operation,
            )
