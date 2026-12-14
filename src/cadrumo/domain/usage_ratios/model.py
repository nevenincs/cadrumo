"""Pydantic model and resolver for the operator's per-category usage-ratio overrides.

Defines :class:`UsageRatioProfile` — the strict, frozen pydantic v2 record
that captures the operator's persisted business / personal split coefficients
— plus :func:`resolve_user_ratio`, the pure helper consumed by
``cadrumo.domain.deductibility`` to look up an override. No registry value
stands in for an absent one: the proportion is a fact about the taxpayer.
The eligibility set :data:`ELIGIBLE_USAGE_RATIO_CATEGORIES` is derived lazily
from the current pinned generation's complete category-profile corpus, never
from one filing year. Each decoded profile retains only that immutable set so
later pure edits perform no hidden authority read. Eligibility gates what a
persisted profile may STORE, so a year-scoped set would invalidate an operator's
stored overrides the moment the filing year rolled over. The year-versioned half -- the statutory multiplier
the law fixes per year -- is read at use time from
:func:`domain.categories.registry.resolve_category_profiles`, which takes the year
explicitly.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Set
from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING, Self, override

from pydantic import BaseModel, Field, PrivateAttr, field_serializer, field_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.unit_proportion import is_unit_proportion
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.governed_fact_boundary import (
    cache_for_authority,
    create_governed_model,
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import (
    GovernedFactSource,
    require_governed_fact_authority,
)
from ..categories.proportionality import effective_usage_ratio
from ..categories.registry import load_category_profiles, resolve_category_profile
from ..categories.spending_category import SpendingCategory
from ..categories.spending_category_catalogue import require_spending_category
from .errors import UsageRatioValidationError

if TYPE_CHECKING:
    from ..calculations.registry.authority import PinnedAuthorityOperation

__all__ = [
    "ELIGIBLE_USAGE_RATIO_CATEGORIES",
    "UsageRatioProfile",
    "UsageRatioReference",
    "create_usage_ratio_profile",
    "eligible_usage_ratio_categories",
    "load_usage_ratio_profile",
    "load_usage_ratio_profile_json",
    "resolve_user_ratio",
    "validate_usage_ratio_bound",
    "validate_usage_ratio_profile",
    "validate_usage_ratio_reference",
]


def validate_usage_ratio_bound(ratio: Decimal, *, label: str) -> Decimal:
    """Return ``ratio`` when it lies in the closed interval ``[0, 1]``, else raise.

    The single authority for the usage-ratio range. Both the persisted
    :class:`UsageRatioProfile` and every transport surface that carries a
    usage ratio route their bound check through this function, so the
    interval is declared once rather than re-stated per call site.

    Args:
        ratio: Candidate usage ratio.
        label: Human-readable subject named in the refusal (a category id
            for the persisted profile, a field name at a transport edge).

    Returns:
        The same ``ratio`` when it is within ``[0, 1]``.

    Raises:
        UsageRatioValidationError: When ``ratio`` falls outside ``[0, 1]``.
    """
    if not is_unit_proportion(ratio):
        raise UsageRatioValidationError(f"usage ratio for {label!r} must be in [0, 1] (got {ratio})")
    return ratio


@cache_for_authority(maxsize=16)
def eligible_usage_ratio_categories(authority: GovernedFactSource) -> frozenset[SpendingCategory]:
    """Return every category the shipped corpus makes eligible for a user ratio.

    Read from the undated corpus rather than from any resolved filing year. A
    category the operator was permitted to override under one filing year must
    stay loadable under the next, and the proportionality kind is one of the
    framework facts that does not vary by year, so year selection would add a
    dependency this set must not have.
    """
    from ..calculations.registry.authority import PinnedAuthorityOperation

    selected = require_explicit_authority(authority, subject="usage-ratio eligibility")
    if not isinstance(selected, PinnedAuthorityOperation):
        raise UsageRatioValidationError(
            "usage-ratio eligibility requires a generation-pinned authority operation",
        )
    profiles = load_category_profiles(operation=selected)
    return frozenset(category for category, profile in profiles.items() if profile.proportionality.kind.is_usage_ratio)


class _EligibleUsageRatioCategories(Set[SpendingCategory]):
    """Legacy ambient view retained until external Wave 2 callers migrate."""

    @override
    def __contains__(self, value: object) -> bool:
        return value in eligible_usage_ratio_categories(
            require_governed_fact_authority(None, subject="usage-ratio eligibility")
        )

    @override
    def __iter__(self) -> Iterator[SpendingCategory]:
        return iter(
            eligible_usage_ratio_categories(require_governed_fact_authority(None, subject="usage-ratio eligibility"))
        )

    @override
    def __len__(self) -> int:
        return len(
            eligible_usage_ratio_categories(require_governed_fact_authority(None, subject="usage-ratio eligibility"))
        )


ELIGIBLE_USAGE_RATIO_CATEGORIES: Set[SpendingCategory] = _EligibleUsageRatioCategories()
"""Categories for which a :class:`UsageRatioProfile` may carry an override.

Resolved on first use inside the calling operation's pinned generation: a
category is eligible iff its projected proportionality kind declares the
usage-ratio evaluator role. The weak-owner cache cannot retain retired
authority generations.
"""


class UsageRatioProfile(BaseModel):
    """The operator's persisted per-category usage-ratio overrides.

    Only categories listed in :data:`ELIGIBLE_USAGE_RATIO_CATEGORIES` may be
    persisted; every other key is rejected by the cross-field validator. The
    bounds validator additionally rejects ``NaN`` / ``Infinity`` Decimal values
    and any ratio outside the inclusive ``[0, 1]`` range. Stored ratios are
    canonicalised by category-value sort order so two equal profiles serialise
    to identical bytes — a property relied on when the encrypted envelope is
    git-tracked.

    The inner mapping is frozen after validation. Callers use
    :meth:`with_ratio` / :meth:`without_ratio` to derive new profiles.

    Attributes:
        ratios: Frozen mapping from :class:`domain.categories.spending_category.SpendingCategory`
            to a :class:`~decimal.Decimal` in ``[0, 1]``.
    """

    model_config = STRICT_FROZEN_CONFIG

    ratios: Mapping[SpendingCategory, Decimal] = Field(
        default_factory=lambda: dict[SpendingCategory, Decimal](),
    )
    _eligibility: frozenset[SpendingCategory] | None = PrivateAttr(default=None)

    @field_validator("ratios", mode="after")
    @classmethod
    @pydantic_validation_boundary
    def _validate_bounds(cls, value: Mapping[SpendingCategory, Decimal]) -> Mapping[SpendingCategory, Decimal]:
        # Pydantic strict-mode Decimal handling rejects NaN / Infinity before this
        # validator runs (both via JSON parse and via Python constructor); the
        # bound check here covers the remaining domain.
        for category, ratio in value.items():
            validate_usage_ratio_bound(ratio, label=category.value)
        # Canonicalise key order so two equal profiles serialise to identical bytes.
        # operator's ``var/financial/usage-ratios.json`` is a candidate for git-tracking;
        # stable ordering prevents spurious diffs when ratios are toggled.
        return MappingProxyType({category: value[category] for category in sorted(value, key=lambda c: c.value)})

    @field_serializer("ratios")
    def _serialize_ratios(self, value: Mapping[SpendingCategory, Decimal]) -> dict[SpendingCategory, Decimal]:
        return dict(value)

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate persisted category keys and eligibility against ``authority``."""
        selected = require_explicit_authority(authority, subject="usage-ratio eligibility")
        for category in self.ratios:
            require_spending_category(category.value, authority=selected)
        eligibility = eligible_usage_ratio_categories(selected)
        invalid = tuple(category for category in self.ratios if category not in eligibility)
        if invalid:
            names = ", ".join(sorted(c.value for c in invalid))
            raise UsageRatioValidationError(f"usage ratios may only target USAGE_RATIO_* categories; rejected: {names}")
        object.__setattr__(self, "_eligibility", eligibility)
        return self

    def with_ratio(
        self,
        category: SpendingCategory,
        ratio: Decimal,
        *,
        authority: GovernedFactSource | None = None,
    ) -> UsageRatioProfile:
        """Return a new :class:`UsageRatioProfile` with one ratio set or replaced.

        Args:
            category: The spending category whose ratio to set.
            ratio: The replacement ratio in ``[0, 1]``.
            authority: Optional explicit authority generation used when the
                profile has not already cached eligibility from governed validation.

        Returns:
            A fresh frozen profile; the receiver is left unchanged.
        """
        eligibility = self._eligibility
        if authority is not None:
            eligibility = eligible_usage_ratio_categories(authority)
        elif eligibility is None:
            scoped = require_governed_fact_authority(None, subject="usage-ratio eligibility")
            eligibility = eligible_usage_ratio_categories(scoped)
        if category not in eligibility:
            raise UsageRatioValidationError(f"category {category.value!r} is not eligible for usage ratios")
        validate_usage_ratio_bound(ratio, label=category.value)
        new_ratios = dict(self.ratios)
        new_ratios[category] = ratio
        updated = self.model_copy(
            update={
                "ratios": MappingProxyType(
                    {item: new_ratios[item] for item in sorted(new_ratios, key=lambda c: c.value)}
                )
            }
        )
        object.__setattr__(updated, "_eligibility", eligibility)
        return updated

    def without_ratio(self, category: SpendingCategory) -> UsageRatioProfile:
        """Return a new :class:`UsageRatioProfile` with one ratio removed.

        A no-op when ``category`` has no current override.

        Args:
            category: The spending category whose override to remove.

        Returns:
            A fresh frozen profile; the receiver is left unchanged.
        """
        new_ratios = dict(self.ratios)
        new_ratios.pop(category, None)
        return self.model_copy(update={"ratios": MappingProxyType(new_ratios)})


def validate_usage_ratio_profile(
    profile: UsageRatioProfile,
    *,
    authority: GovernedFactSource,
) -> UsageRatioProfile:
    """Validate an existing :class:`UsageRatioProfile` against ``authority``."""
    return validate_governed_model(profile, authority=authority)


def create_usage_ratio_profile(
    *,
    authority: GovernedFactSource,
    ratios: Mapping[SpendingCategory, Decimal] | None = None,
) -> UsageRatioProfile:
    """Construct and govern-validate a :class:`UsageRatioProfile`."""
    if ratios is None:
        return create_governed_model(UsageRatioProfile, authority=authority)
    return create_governed_model(UsageRatioProfile, authority=authority, ratios=ratios)


def load_usage_ratio_profile(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> UsageRatioProfile:
    """Decode and govern-validate a :class:`UsageRatioProfile` from raw data."""
    return load_governed_model(UsageRatioProfile, data, authority=authority, strict=strict)


def load_usage_ratio_profile_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> UsageRatioProfile:
    """Decode and govern-validate a :class:`UsageRatioProfile` from JSON."""
    return load_governed_model_json(UsageRatioProfile, payload, authority=authority, strict=strict)


def resolve_user_ratio(profile: UsageRatioProfile, category: SpendingCategory) -> Decimal | None:
    """Return the operator's persisted ratio for ``category``, or ``None`` if unset.

    Pure helper consumed by ``cadrumo.domain.deductibility``. When the return
    value is ``None`` the proportion is undeclared and the caller treats the
    deduction as unresolved rather than substituting a registry value.

    Args:
        profile: The operator's currently persisted :class:`UsageRatioProfile`.
        category: The spending category whose ratio to resolve.

    Returns:
        The user-configured ratio, or ``None`` if the category has no override.
    """
    return profile.ratios.get(category)


class UsageRatioReference(BaseModel):
    """Validated reference from one ledger transaction to a usage-ratio profile entry."""

    model_config = STRICT_FROZEN_CONFIG

    usage_ratio_id: str = Field(min_length=1, max_length=128)
    category: SpendingCategory
    ratio: Decimal


def validate_usage_ratio_reference(
    profile: UsageRatioProfile,
    *,
    category_id: str | None,
    usage_ratio_id: str,
    business_pct: Decimal | None = None,
    year: int,
    operation: PinnedAuthorityOperation,
) -> UsageRatioReference:
    """Validate a ledger transaction's usage-ratio reference against ``profile``.

    Usage-ratio profiles are keyed by :class:`SpendingCategory`; therefore a
    persisted ledger reference must be the concrete category value, not a CLI
    alias or a parallel identifier. When a row also carries ``business_pct``,
    that degree of use, carried through the category's IRPF rule for
    ``year``, must equal the referenced profile ratio, so the stored
    transaction fact and its proportionality source cannot drift. The row
    holds the degree of use because IVA deducts it; the profile holds the
    IRPF-effective share, which for home-office suministros is the degree of
    use times the statutory multiplier.

    Returns:
        The validated :class:`UsageRatioReference` anchored to the profile.
    """
    if category_id is None:
        raise UsageRatioValidationError("usage_ratio_id requires category_id on the ledger transaction")
    try:
        category = require_spending_category(category_id, authority=operation)
    except RegistryValidationError as exc:
        raise UsageRatioValidationError(f"category_id {category_id!r} is not a spending category") from exc
    try:
        ratio_category = require_spending_category(usage_ratio_id, authority=operation)
    except RegistryValidationError as exc:
        raise UsageRatioValidationError(
            f"usage_ratio_id {usage_ratio_id!r} must be a concrete eligible spending category",
        ) from exc
    if ratio_category != category:
        raise UsageRatioValidationError(
            "usage_ratio_id must match the ledger transaction category_id because "
            "usage-ratio profiles are category-keyed",
        )
    if ratio_category not in eligible_usage_ratio_categories(operation):
        raise UsageRatioValidationError(f"usage_ratio_id {usage_ratio_id!r} is not eligible for usage ratios")
    ratio = resolve_user_ratio(profile, ratio_category)
    if ratio is None:
        raise UsageRatioValidationError(f"usage_ratio_id {usage_ratio_id!r} is not configured in the active bucket")
    if business_pct is not None:
        rule = resolve_category_profile(ratio_category, year, operation=operation).proportionality
        if effective_usage_ratio(rule, business_pct) != ratio:
            raise UsageRatioValidationError(
                f"business_pct {business_pct} does not match usage_ratio_id {usage_ratio_id!r} ratio {ratio}",
            )
    return UsageRatioReference(usage_ratio_id=usage_ratio_id, category=ratio_category, ratio=ratio)
