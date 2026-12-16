"""The production digest of the values a recorded modelo export cites, read while its sandbox is open.

The export event's identity covers that digest, yet the receipt does not carry
it. The digest is derived here by the production function that produces it, from
the profile the export was made in, so evidence checks need no second digest.
"""

from __future__ import annotations

from pydantic import JsonValue

from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.application.modelo.operation_shared import resolve_active_workflow_profile
from cadrumo.core.config import load_settings
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.entrypoints.operation_composition_inputs import build_export_cited_values_reader

from .export_evidence import modelo_export_recorded_event
from .runtime_fixture import sandbox_instant


def modelo_export_cited_values_digest(
    document: dict[str, JsonValue] | None, *, argv: tuple[str, ...], profile_id: str, workdir: str
) -> str | None:
    """The digest of what a just-made modelo export's file cites, or ``None`` when ``document`` is no such export.

    Only a receipt that verifies as an export made in this sandbox is read, so
    a frame that is not one costs nothing and a refused export has no digest.
    """
    if document is None:
        return None
    recorded = modelo_export_recorded_event(document, argv=argv, profile_id=profile_id, workdir=workdir)
    if recorded is None:
        return None
    evidence, actor, exported = recorded
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        objects = secure_object_repository_for_bucket(profile_id, load_settings())
        profile = resolve_active_workflow_profile(operation)
        revision = (
            CalculationRevisionCatalogueRepository(
                bucket_id=profile_id,
                objects=objects,
                m303_rectificativa_taxpayer_tax_id=profile.tax_id,
            )
            .load(operation=operation)
            .get(evidence.calculation_revision_id)
        )
        if revision is None:
            return None
        reader = build_export_cited_values_reader(profile_id, operation, objects)
        return reader(revision, exported, sandbox_instant(authority=operation), actor)
