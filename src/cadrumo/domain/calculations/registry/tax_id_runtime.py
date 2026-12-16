"""Authority-aware runtime operations for Spanish tax identifiers."""

from __future__ import annotations

from datetime import date

from ....core.identity.documents import IdentityDocument, validate_identity
from ....core.identity.tax_id import validate_spanish_tax_id
from .governed_fact_scope import GovernedFactSource
from .tax_id_format import runtime_tax_id_format


def validate_runtime_spanish_tax_id(
    value: str, *, effective_date: date | None = None, authority: GovernedFactSource
) -> str:
    """Validate one identifier through ``authority``'s tax-ID format."""
    return validate_spanish_tax_id(value, runtime_tax_id_format(effective_date=effective_date, authority=authority))


def validate_runtime_identity(
    candidate: object, *, effective_date: date | None = None, authority: GovernedFactSource | None = None
) -> IdentityDocument:
    """Classify one identifier through ``authority``'s tax-ID format, or the scope's when none is given."""
    return validate_identity(candidate, runtime_tax_id_format(effective_date=effective_date, authority=authority))


__all__ = ["validate_runtime_identity", "validate_runtime_spanish_tax_id"]
