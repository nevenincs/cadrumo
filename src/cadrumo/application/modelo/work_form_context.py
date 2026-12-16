"""Shared indexes for one canonical Modelo work-form projection.

Core types: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`,
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal

from ...core.absence_attestation_family import AbsenceAttestationFamily
from ...core.casilla_id import CasillaId
from ...core.external_constants import OutputLanguage
from ...domain.calculations.registry.export_field_casilla import (
    export_field_casilla_id,
    layout_fields_in_emission_order,
)
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.schema import BindingDefinition, ModeloRevision, RegistrySnapshot
from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
from ...domain.iva.refund_eligibility import RedemeEnrolmentState
from ...domain.modelos.calculation_revision import FILED_REVISION_STATES, CalculationRevision
from ...domain.modelos.calculation_revision_sources import (
    CalculationSourceRef,
    bound_binding_source_refs,
    bound_input_source_refs,
)
from ..calculations.cross_period_clean_state import declared_attestable_carry_requirements
from ..calculations.cross_period_models import CrossPeriodDependencyRequirement
from .binding_resolution import resolve_declaration_address_inputs
from .calculation_note_gate import NO_SOURCE_DISAGREEMENT_RESOLUTIONS, SourceDisagreementResolutions
from .calculation_required_inputs import calculation_required_inputs
from .caller_context import caller_context_of
from .edit_models import (
    ModeloEditNonWritableBindingOverrideSurfaceEntryV1,
    ModeloEditNonWritableScalarSurfaceEntryV1,
    ModeloEditPermittedSurfaceEntryV1,
    ModeloEditWritableBindingOverrideSurfaceEntryV1,
    ModeloEditWritableScalarSurfaceEntryV1,
)
from .required_inputs import filer_required_casilla_ids
from .work_form_localization import render_box_locator_patterns
from .work_review import ModeloWorkReview, ModeloWorkReviewCasilla


def _review_indexes(
    review: ModeloWorkReview,
) -> tuple[dict[str, ModeloWorkReviewCasilla], dict[str, set[str]]]:
    rows = {row.casilla_id: row for row in review.casillas}
    fed_casillas: dict[str, set[str]] = {}
    for row in review.casillas:
        refs = (
            *(origin.binding_id for origin in row.concrete_bindings),
            *(() if row.concrete_formula is None else row.concrete_formula.operand_refs),
        )
        for ref in refs:
            fed_casillas.setdefault(ref, set()).add(row.casilla_id)
    return rows, fed_casillas


def _registry_indexes(
    snapshot: RegistrySnapshot,
) -> tuple[dict[str, CasillaDefinition], dict[str, BindingDefinition], dict[str, str]]:
    casillas = {item.id: item for item in snapshot.revision.casillas}
    bindings = {item.id: item for item in snapshot.revision.bindings}
    casilla_by_binding: dict[str, str] = {}
    for casilla in snapshot.revision.casillas:
        for binding_id in (casilla.binding, *casilla.alternate_bindings):
            if binding_id is not None:
                casilla_by_binding.setdefault(binding_id, casilla.id)
    return casillas, bindings, casilla_by_binding


def _surface_index(
    permitted_surface: tuple[ModeloEditPermittedSurfaceEntryV1, ...] | None, *, filed: bool
) -> dict[tuple[str, str], ModeloEditPermittedSurfaceEntryV1] | None:
    if permitted_surface is None or filed:
        return None
    return {_surface_key(entry): entry for entry in permitted_surface}


def _aeat_data_binding_ids(revision: CalculationRevision | None) -> frozenset[str]:
    if revision is None or caller_context_of(revision).borrador_snapshot_id is None:
        return frozenset[str]()
    return frozenset(revision.bindings_sourced_from_borrador)


def _export_position_index(
    snapshot: RegistrySnapshot, bindings: dict[str, BindingDefinition]
) -> dict[tuple[str, int], set[str]]:
    casillas_by_export_position: dict[tuple[str, int], set[str]] = {}
    for export_layout in snapshot.revision.export_layouts:
        for record, field in layout_fields_in_emission_order(export_layout):
            target = export_field_casilla_id(record, field, bindings=bindings)
            if target is not None and field.offset is not None:
                for coordinate in (record.id, record.record_type):
                    casillas_by_export_position.setdefault((coordinate, field.offset), set()).add(target)
    return casillas_by_export_position


def _export_decimal_index(revision: ModeloRevision, bindings: dict[str, BindingDefinition]) -> dict[str, int]:
    decimals: dict[str, int] = {}
    for layout in revision.export_layouts:
        for record, field in layout_fields_in_emission_order(layout):
            target = export_field_casilla_id(record, field, bindings=bindings)
            if target is not None and field.decimals is not None:
                decimals.setdefault(target, field.decimals)
    return decimals


def export_decimal_index(revision: ModeloRevision) -> dict[str, int]:
    """The implied decimals of the export field that emits each casilla of ``revision``, by casilla.

    ``revision`` is a :class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`.
    """
    return _export_decimal_index(revision, {item.id: item for item in revision.bindings})


class WorkFormContext:
    """Everything one form build reads, indexed once."""

    def export_decimals(self, casilla_id: str) -> int | None:
        """The implied decimals of the export field that emits one casilla, read once per form."""
        if self._export_decimals is None:
            self._export_decimals = _export_decimal_index(self.snapshot.revision, self.bindings)
        return self._export_decimals.get(casilla_id)

    @property
    def earlier_return_carries(self) -> Mapping[BindingId, tuple[CrossPeriodDependencyRequirement, ...]]:
        """The earlier returns each scalar carry of this declaration reads, read once per form.

        A carry absent here reads no earlier return for this period, such as an
        earlier-quarter carry of a first quarter.
        """
        if self._earlier_return_carries is None:
            self._earlier_return_carries = declared_attestable_carry_requirements(self.snapshot)
        return self._earlier_return_carries

    @property
    def box_locators(self) -> tuple[re.Pattern[str], ...]:
        """The modelo's box-locator help sentences, rendered once per form."""
        if self._box_locators is None:
            self._box_locators = render_box_locator_patterns(self.snapshot.modelo.id)
        return self._box_locators

    def __init__(
        self,
        *,
        review: ModeloWorkReview,
        snapshot: RegistrySnapshot,
        revision: CalculationRevision | None,
        permitted_surface: tuple[ModeloEditPermittedSurfaceEntryV1, ...] | None,
        entered_casilla_ids: frozenset[CasillaId] | None,
        overridden_binding_ids: frozenset[BindingId] | None,
        language: OutputLanguage,
        unworked_casilla_ids: frozenset[str] = frozenset(),
        element_names: Mapping[str, str] | None = None,
        known_truths: Mapping[BindingId, bool] | None = None,
        resolutions: SourceDisagreementResolutions = NO_SOURCE_DISAGREEMENT_RESOLUTIONS,
        redeme: RedemeEnrolmentState = RedemeEnrolmentState.UNSTATED,
        authority: GovernedFactSource,
    ) -> None:
        """Index one work review and its pinned revision for repeated form lookups.

        ``resolutions`` are the source disagreements the operator accepted, which
        the form's hold on filing lifts exactly as the gate does.

        ``redeme`` is the filer's stated inscription in the Registro de
        devolución mensual, which the settlement result needs to answer whether
        a carried IVA credit may be elected as a refund in this period.
        """
        self.review = review
        self.authority = authority
        self.redeme = redeme
        self.resolutions = resolutions
        self.element_names: Mapping[str, str] = element_names or {}
        self.unworked = unworked_casilla_ids
        self.language = language
        self.revision = revision
        self.rows, self.fed_casillas = _review_indexes(review)
        self.casillas, self.bindings, self.casilla_by_binding = _registry_indexes(snapshot)
        self.snapshot = snapshot
        self._export_decimals: dict[str, int] | None = None
        self._box_locators: tuple[re.Pattern[str], ...] | None = None
        self._earlier_return_carries: Mapping[BindingId, tuple[CrossPeriodDependencyRequirement, ...]] | None = None
        self.required: frozenset[str] = filer_required_casilla_ids(snapshot.revision)
        self.calculation_required = calculation_required_inputs(
            snapshot.revision, registry_period=review.period.registry_token, known_truths=known_truths
        )
        self.filed = review.lifecycle_state in FILED_REVISION_STATES
        self.surface = _surface_index(permitted_surface, filed=self.filed)
        self.aeat_data_bindings = _aeat_data_binding_ids(revision)
        self.entered = entered_casilla_ids
        self.overridden = overridden_binding_ids
        self.cleared: frozenset[str] = frozenset(() if revision is None else revision.cleared_casilla_ids)
        # The boxes a source resolver handed the calculation a value for, apart from any binding.
        self.source_supplied: Mapping[CasillaId, CalculationSourceRef] = (
            {} if revision is None else bound_input_source_refs(revision.source_provenance)
        )
        # The bindings a source resolver supplied where the registry leaves the value to the filer.
        self.source_supplied_bindings: Mapping[BindingId, CalculationSourceRef] = (
            {} if revision is None else bound_binding_source_refs(revision.source_provenance)
        )
        self.stated = _stated_absences(revision, self.bindings)
        self.placed_boxes: dict[str, str] = {}
        self.casillas_by_export_position = _export_position_index(snapshot, self.bindings)
        # The identification boxes the declaration fills from its own address, with the values it gives them.
        address = resolve_declaration_address_inputs(
            snapshot.revision, filing_year=review.filing_year, period=review.period
        )
        self.address_values: Mapping[str, Decimal | str] = {
            **{str(casilla_id): value for casilla_id, value in address.casilla_inputs.items()},
            **{str(casilla_id): value for casilla_id, value in address.text_casilla_inputs.items()},
        }


def _stated_absences(
    revision: CalculationRevision | None, bindings: Mapping[str, BindingDefinition]
) -> dict[BindingId, AbsenceAttestationFamily]:
    """The carries the filer stated hold nothing, each with the family of the statement its binding declares."""
    layer = None if revision is None else revision.operator_layer
    stated: dict[BindingId, AbsenceAttestationFamily] = {}
    for binding_id in () if layer is None else layer.attested_binding_ids:
        binding = bindings.get(binding_id)
        if binding is not None and binding.absence_attestation is not None:
            stated[binding_id] = binding.absence_attestation
    return stated


def _surface_key(entry: ModeloEditPermittedSurfaceEntryV1) -> tuple[str, str]:
    if isinstance(entry, (ModeloEditWritableScalarSurfaceEntryV1, ModeloEditNonWritableScalarSurfaceEntryV1)):
        return ("casilla", entry.casilla_id)
    if isinstance(
        entry, (ModeloEditWritableBindingOverrideSurfaceEntryV1, ModeloEditNonWritableBindingOverrideSurfaceEntryV1)
    ):
        return ("binding", entry.binding_id)
    return (entry.kind, "")
