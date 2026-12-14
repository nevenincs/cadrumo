"""Canonical descendant model assembled from factual legal responsibilities."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    validate_governed_model,
)
from .descendant_guarderia import DescendantGuarderiaMixin
from .descendant_madrid import DescendantMadridMixin

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource


class DescendantInfo(
    DescendantGuarderiaMixin,
    DescendantMadridMixin,
):
    """Structured per-descendant facts with statutory behavior surfaces."""


def validate_descendant_info(
    descendant: DescendantInfo,
    *,
    authority: GovernedFactSource,
) -> DescendantInfo:
    """Validate an existing :class:`DescendantInfo` against ``authority``."""
    return validate_governed_model(descendant, authority=authority)


def create_descendant_info(*, authority: GovernedFactSource, **fields: object) -> DescendantInfo:
    """Construct and govern-validate a :class:`DescendantInfo`."""
    return load_governed_model(DescendantInfo, fields, authority=authority)


def load_descendant_info(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> DescendantInfo:
    """Decode and govern-validate a :class:`DescendantInfo` from raw data."""
    return load_governed_model(DescendantInfo, data, authority=authority, strict=strict)


def load_descendant_info_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> DescendantInfo:
    """Decode and govern-validate a :class:`DescendantInfo` from JSON."""
    return load_governed_model_json(DescendantInfo, payload, authority=authority, strict=strict)


__all__ = [
    "DescendantInfo",
    "create_descendant_info",
    "load_descendant_info",
    "load_descendant_info_json",
    "validate_descendant_info",
]
