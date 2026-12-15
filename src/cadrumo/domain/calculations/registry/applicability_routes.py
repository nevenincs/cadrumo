"""Tax-route primitives for modelo applicability."""

from __future__ import annotations

from enum import StrEnum, auto

from ...contribuyente.entity_type import (
    EntityType,
    entity_type_attribution_entity_token,
    entity_type_legal_entity_token,
    entity_type_natural_person_token,
)
from .governed_fact_scope import GovernedFactSource

__all__ = ["TaxRoute", "tax_route_for_entity_type"]


class TaxRoute(StrEnum):
    """The tax branch a taxpayer profile routes to."""

    IRPF = "irpf"
    IMPUESTO_SOCIEDADES = "impuesto_sociedades"
    ATTRIBUTION_PASS_THROUGH = auto()
    INCOMPLETE = "incomplete"


def tax_route_for_entity_type(entity_type: EntityType, *, authority: GovernedFactSource) -> TaxRoute:
    """Resolve the tax route against the entity tokens ``authority`` declares."""
    if entity_type == entity_type_natural_person_token(authority=authority):
        return TaxRoute.IRPF
    if entity_type == entity_type_legal_entity_token(authority=authority):
        return TaxRoute.IMPUESTO_SOCIEDADES
    if entity_type == entity_type_attribution_entity_token(authority=authority):
        return TaxRoute.ATTRIBUTION_PASS_THROUGH
    raise ValueError(f"entity type {entity_type!r} has no declared tax route")
