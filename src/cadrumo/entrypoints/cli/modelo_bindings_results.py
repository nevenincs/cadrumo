"""Typed ``--json`` payload schemas for the modelo ``bindings`` sub-app.

Extracted from :mod:`~entrypoints.cli.modelo_results` to keep that
module under its size budget (`aeat-architecture-boundaries`,
`aeat-architecture-boundaries`), following the split pattern already
established by :mod:`~entrypoints.cli.modelo_aux_payloads`,
:mod:`~entrypoints.cli.modelo_revision_payload_parts`, and
:mod:`~entrypoints.cli.modelo_work_revision_payloads`. Covers the
``modelo bindings list`` and ``modelo bindings resolve`` (preview) command
envelopes. Every class declared here is a strict
:class:`OutputSchema` subclass referenced by
production-authored CommandSpec as deferred public schema targets for the bindings-list and
bindings-resolve command JSON-contract surface.

Per `aeat-registry-bindings`, every row here carries the binding's
regulatory grounding (``legal_refs`` / ``source_refs``) at parity with the
casilla-side payloads
(:class:`~application.reference_catalogue_contracts.CasillaRowPayload`).

See Also:
    :mod:`~entrypoints.cli.modelo_results`
        Holds the remaining modelo payload families; bindings payloads are
        consumed directly from this focused module.
"""

from __future__ import annotations

from ...application.modelo.query_read_contracts import ModeloBindingCalculatedValueV1, ModeloBindingsCalculationV1
from ...core.identity.digest import ContentDigest
from ...core.json_contract import OutputSchema
from ...domain.calculations.registry.ids import BindingId, RelationId
from ...domain.calculations.registry.schema_base import LegalRefs, SourceRefs


class BindingGroundingPayload(OutputSchema):
    """Identity and regulatory grounding shared by every binding row payload.

    Per `aeat-registry-bindings`, an operator-facing binding value
    carries its ``legal_refs`` / ``source_refs`` and its typed source kind at
    parity with the casilla half. The ``bindings list`` and ``bindings
    resolve`` (preview) surfaces describe the *same* binding, so they declare
    that grounding once here rather than twice: a constraint relaxed for one
    surface would otherwise leave the other silently covered, and operator
    list JSON could carry provenance the preview JSON refuses.

    Subclasses add only the fields that genuinely differ between the two
    surfaces -- listing context and input channel for the list row, the
    resolved override value for the preview row.
    """

    binding_id: BindingId
    source: str
    """The typed :class:`~core.aggregation.BindingSourceKind` value rendered as a string."""
    readiness: str
    typed_enum: str | None
    legal_refs: LegalRefs
    source_refs: SourceRefs
    relation_inputs: tuple[RelationId, ...] = ()
    """Registry relation ids that feed this binding's value.

    Non-empty only for ``source = "relation_prefill"`` bindings, where the
    operator supplies each value through ``--relation RELATION_ID=VALUE``
    rather than ``--binding``. Derived from the resolved revision's
    fold slots (:class:`~domain.calculations.registry.relation_prefill_bindings.RelationPrefillProvider`
    ``target_binding``), so a relation-fed binding's source is discoverable
    before a calculation is attempted, for any modelo.
    """


class BindingListRowPayload(BindingGroundingPayload):
    """One binding row in the bindings list output.

    Adds the listing context (which modelo/revision/period the row was listed
    for), the input channel, and borrador capability to the shared
    :class:`BindingGroundingPayload` identity and grounding.
    """

    modelo: str
    revision: str
    filing_year: int | None
    period: str | None
    input_channel: str
    borrador_capable: bool


class ModeloBindingsListResult(OutputSchema):
    """Bindings list result."""

    operation: str = "modelo.bindings.list"
    authority_generation: ContentDigest
    modelo_filter: str | None
    year_filter: int | None
    period_filter: str | None
    missing_filter: bool
    binding_count: int
    bindings: tuple[BindingListRowPayload, ...]


class BindingPreviewRowPayload(BindingGroundingPayload):
    """One binding preview row with its stored calculated value and optional override.

    Adds both to the shared :class:`BindingGroundingPayload` identity and
    grounding. ``calculated`` is absent when the current calculation stored no
    single value for the binding.
    """

    calculated: ModeloBindingCalculatedValueV1 | None
    calculated_row_count: int
    override: str | None


class ModeloBindingsPreviewResult(OutputSchema):
    """Bindings resolve result."""

    operation: str = "modelo.bindings.resolve"
    authority_generation: ContentDigest
    modelo: str
    revision: str
    filing_year: int | None
    period: str | None
    override_count: int
    binding_count: int
    calculation: ModeloBindingsCalculationV1 | None
    bindings: list[BindingPreviewRowPayload]
