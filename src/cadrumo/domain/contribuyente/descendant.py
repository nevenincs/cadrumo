"""Canonical descendant model assembled from factual legal responsibilities."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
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


def create_descendant_info(*, authority: GovernedFactSource, **fields: object) -> DescendantInfo:
    """Construct and govern-validate a :class:`DescendantInfo`."""
    return load_governed_model(DescendantInfo, fields, authority=authority)


__all__ = [
    "DescendantInfo",
    "create_descendant_info",
]
