"""Domain-side calculation-revision catalogue port surface.

This module owns the pure calculation-revision catalogue vocabulary: the
:class:`CalculationRevisionPersistenceError` raised at the storage boundary, the
:func:`upsert_calculation_revision` pure mutator, and the namespace /
schema-version constants that name the persisted envelope contract. The concrete
encrypted SQL repository lives in the persistence adapter
:class:`~cadrumo.adapters.persistence.profile.modelos_calculation.CalculationRevisionCatalogueRepository`,
behind the read-side
:class:`~CalculationRevisionCatalogueRepositoryProtocol`; the
domain package depends only on the structural port.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..calculations.registry.governed_fact_boundary import authority_context, validate_governed_model
from ..calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope
from .calculation_revision import CalculationRevision, CalculationRevisionCatalogue
from .errors import ModeloError

if TYPE_CHECKING:
    from .calculation_revision_aggregate import CalculationRevisionAggregateContext


class CalculationRevisionPersistenceError(ModeloError):
    """Raised when the calculation-revision catalogue cannot be persisted or loaded.

    This wraps storage-boundary failures from the persistence adapter's
    :class:`~cadrumo.adapters.persistence.profile.modelos_calculation.CalculationRevisionCatalogueRepository`
    while preserving translated recovery context for callers.
    """


def upsert_calculation_revision(
    catalogue: CalculationRevisionCatalogue,
    revision: CalculationRevision,
    *,
    aggregate_context: CalculationRevisionAggregateContext | None = None,
    authority: GovernedFactSource | None = None,
) -> CalculationRevisionCatalogue:
    """Return a new :class:`CalculationRevisionCatalogue` with ``revision`` inserted or replaced.

    Args:
        catalogue: Source catalogue to update.
        revision: The :class:`CalculationRevision` to insert or replace.
        aggregate_context: Joined authorities required when ``revision`` is a
            context-bound rectificativa revision.
        authority: Optional governed-fact authority pinning validation.
    """
    mapping = dict(catalogue.revisions)
    mapping[revision.calculation_revision_id] = revision
    resolved_authority = authority if authority is not None else governed_facts_in_scope()
    if aggregate_context is None:
        if revision.amendment_identity is not None:
            # An amendment is validated with the catalogue; refused here unless it needs no joined authority.
            updated = CalculationRevisionCatalogue(revisions=mapping)
            return validate_governed_model(updated, authority=authority) if authority is not None else updated
        # The carried revisions were validated, with their joined authorities,
        # when the catalogue was loaded; rebuilding it would re-run that
        # validation without them. Each stays keyed by its own id.
        updated = catalogue.model_copy(update={"revisions": mapping})
        if authority is not None:
            validate_governed_model(revision, authority=authority)
        return updated
    from .calculation_revision_aggregate import CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY

    context = (
        authority_context(resolved_authority, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: aggregate_context})
        if resolved_authority is not None
        else {CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: aggregate_context}
    )
    validated = CalculationRevisionCatalogue.model_validate(
        {"revisions": mapping},
        context=context,
    )
    return validate_governed_model(validated, authority=authority) if authority is not None else validated


__all__ = [
    "CalculationRevisionPersistenceError",
    "upsert_calculation_revision",
]
