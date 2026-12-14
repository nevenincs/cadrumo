"""Canonical application-layer source resolution contracts.

The source mesh is the calculation-facing envelope for values derived from
bucket-local ledgers, invoices, prior filings, profile facts, borrador data,
relation prefill, and other registry-declared sources. A
:class:`CalculationSourceContext` binds the active bucket, modelo,
:class:`Period`, and selected :class:`ModeloRevision`; each
:class:`ModeloSourceResolver` claims one or more :class:`BindingSourceKind`
members and returns a :class:`CalculationSourceResolution`.

``CalculationSourceResolution`` is the single resolved-source carrier consumed
by modelo calculation. It carries decimal, enum, date, boolean, row-indexed binding,
relation, bound-casilla, detail-row, transaction-id, diagnostic, and provenance
channels. Exclusive merges use :func:`merge_source_resolutions`; precedence overlays use
:func:`merge_source_resolutions_by_precedence`; and
:func:`collect_unhandled_source_diagnostics` is the no-silent-blank safety net
for declared binding sources without an enrolled resolver.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, ClassVar, Final, Protocol, Self, runtime_checkable

from pydantic import BaseModel, Field, InstanceOf, TypeAdapter, field_serializer, field_validator, model_validator

from ...core.aggregation import BindingSourceKind, BindingValueOutcome, CalculationSourceLineageRole
from ...core.casilla_id import CasillaId
from ...core.decimal.coercion import coerce_decimal
from ...core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.filing_year import FilingYear
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import SnapshotId, WorkUnitId
from ...core.irnr import M210GrossIncomeSourceMode
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.period import Period
from ...core.prose_elision import ElidedProse
from ...core.type_adapters import OBJECT_TUPLE_ADAPTER, STR_KEYED_MAPPING_ADAPTER
from ...domain.calculations.record_row_membership import ClosedRecordRowSet, validate_closed_record_row_sets
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.calculations.registry.form_codes import require_form_width_for
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.ids import (
    BindingId,
    LegalRefId,
    ModeloId,
    RelationId,
    SourceRefId,
)
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.calculations.row_casilla import DirectRowMaterializationProvenance, RowCasillaKey
from ...domain.calculations.row_coordinate import index_unique_row_coordinates
from ...domain.calculations.row_source_identity import RowBindingKey, RowSourceIdentity
from ...domain.modelos.calculation_revision import (
    empty_row_casilla_provenance,
    empty_row_casilla_values,
    empty_row_source_identities,
)
from ...domain.modelos.calculation_revision_m303_handoff import M303RegimenSimplificadoAnnualSummaryHandoff
from ...domain.modelos.calculation_revision_operator_layer import RowCarryAttestation
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ...domain.modelos.profile_read_fingerprint import ProfileReadFingerprint
from ...domain.modelos.row_models import ModeloDetailRow
from ...domain.modelos.source_disagreement import SourceDisagreementFact
from ..modelo.work_profile import ModeloWorkProfile
from .source_diagnostic_reason import CalculationSourceDiagnosticReason

RowBindingValue = str | Decimal | int | bool

_ROW_BINDING_VALUES = TypeAdapter(dict[RowBindingKey, RowBindingValue])


_ROW_SOURCE_IDENTITIES = TypeAdapter(dict[RowBindingKey, RowSourceIdentity])

_ROW_CASILLA_VALUES = TypeAdapter(dict[RowCasillaKey, Decimal])

_ROW_CASILLA_PROVENANCE = TypeAdapter(dict[RowCasillaKey, DirectRowMaterializationProvenance])


def _empty_row_binding_values() -> dict[RowBindingKey, RowBindingValue]:
    return {}


class SourceMeshError(CoreValidationError):
    """Raised when a ``CalculationSourceMesh`` field validator rejects an invariant.

    Replaces bare :exc:`ValueError` at the ``owned_sources`` uniqueness / blank
    guards and the ``source_transaction_ids`` uniqueness / blank guards so
    callers receive a typed, registry-bound, localized error. Its canonical
    registered ancestry is :class:`~core.errors.hierarchy.CoreValidationError`; pydantic
    field validators translate it to ``ValueError`` at their narrow boundary.
    """

    def __init__(self, message_key: str) -> None:
        """Create a localized source mesh validation error."""
        super().__init__(message_key, translated_message=message_key)


def _list_form_rows(items: tuple[object, ...]) -> list[dict[str, object]] | None:
    """Return a row channel's list-form entries, or ``None`` when one is not a mapping.

    ``None`` hands the raw items back to field validation, which then rejects them
    with the channel's own type error.
    """
    if not all(isinstance(item, Mapping) for item in items):
        return None
    return [STR_KEYED_MAPPING_ADAPTER.validate_python(item) for item in items]


def _list_form_row_binding_value(row: Mapping[str, object]) -> object:
    row_value = row.get("value")
    if row.get("value_kind") != "decimal":
        return row_value
    decimal_value = coerce_decimal(row_value)
    if decimal_value is None:
        raise SourceMeshError("aggregation.source_mesh.errors.row_binding_value_invalid")
    return decimal_value


def _list_form_row_casilla_value(row: Mapping[str, object]) -> Decimal:
    row_value = coerce_decimal(row.get("value"))
    if row_value is None:
        raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_value_invalid")
    return row_value


def _duplicate_row_binding_coordinate(_coordinate: object) -> SourceMeshError:
    return SourceMeshError("aggregation.source_mesh.errors.duplicate_row_binding_coordinate")


def _duplicate_row_casilla_coordinate(_coordinate: object) -> SourceMeshError:
    return SourceMeshError("aggregation.source_mesh.errors.duplicate_row_casilla_coordinate")


def _binding_source_for_token(value: object) -> BindingSourceKind | None:
    if isinstance(value, BindingSourceKind):
        return value
    if not isinstance(value, str):
        return None
    token = value.strip()
    if not token:
        return None
    try:
        return BindingSourceKind(token)
    except ValueError:
        return None


def _infer_binding_source(payload: object) -> object:
    """Hydrate ``binding_source`` when the free ``source_kind`` token is canonical."""
    if not isinstance(payload, Mapping):
        return payload
    data = STR_KEYED_MAPPING_ADAPTER.validate_python(payload)
    source = _binding_source_for_token(data.get("source_kind"))
    source_kind = data.get("source_kind")
    if isinstance(source_kind, BindingSourceKind):
        data["source_kind"] = source_kind.value

    explicit = data.get("binding_source")
    if explicit is None:
        if source is not None:
            data["binding_source"] = source
        return data

    explicit_source = _binding_source_for_token(explicit)
    if explicit_source is not None:
        data["binding_source"] = explicit_source
    if source is not None and explicit_source is not None and source is not explicit_source:
        raise SourceMeshError("aggregation.source_mesh.errors.binding_source_mismatch")
    return data


class CompositeSourceResolverId(StrEnum):
    """Closed identities owned only by source-resolution composition."""

    EXCLUSIVE_MESH = "source_mesh"
    PRECEDENCE_MESH = "source_mesh_precedence"


class CalculationSourceContext(BaseModel):
    """Context supplied to a calculation source resolver.

    The ``period`` field is the typed :class:`~core.period.Period` value
    carrying both the filing year and the bare registry period code.  Consumers
    that need the raw token for a downstream ``str``-typed API should use
    ``context.period.registry_token``; those that need only the year can use
    ``context.period.filing_year`` (which mirrors ``context.filing_year``).

    ``profile`` is the profile the calculation loaded once for ``bucket_id``.
    A resolver that needs profile facts reads them here rather than decrypting
    the record again; it is ``None`` only for contexts built outside a
    calculation command.

    ``operation`` retains the caller's
    :class:`~cadrumo.domain.calculations.registry.authority.PinnedAuthorityOperation`
    across source admission. It is transient and excluded from serialized
    context data.
    """

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    # Normal calculate routes carry the exact selected work unit.  Legacy
    # resolver-unit tests may intentionally construct a context without one;
    # a resolver that requires target calculation identity must refuse that
    # incomplete context rather than select by coordinate alone.
    work_unit_id: WorkUnitId | None = None
    modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: Period
    revision: ModeloRevision
    # What the operator entered directly, for a resolver whose table the operator
    # may share. Transient: a resolver reads it, nothing persists it from here.
    caller_binding_values: dict[BindingId, Decimal] = Field(default_factory=dict, exclude=True, repr=False)
    caller_enum_binding_values: dict[BindingId, str] = Field(default_factory=dict, exclude=True, repr=False)
    # The boxes the operator typed, for a resolver whose boxes the filer may also
    # fill and whose finding the typed figure settles. Transient, like the above.
    caller_casilla_ids: frozenset[CasillaId] = Field(default_factory=frozenset, exclude=True, repr=False)
    # Per income family without a calculator, the digest of its ledger rows when the
    # operator entered its figures by hand; replayed from the operator layer, transient.
    income_family_entry_digests: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    caller_row_attestations: tuple[RowCarryAttestation, ...] = Field(default=(), exclude=True, repr=False)
    """The operator's per-row statements of a carry no source holds, for the resolver owning those rows."""
    m210_official_tipo_renta_code: str | None = Field(default=None, min_length=1, max_length=16)
    m210_gross_income_source_mode: M210GrossIncomeSourceMode | None = None
    calculated_at: datetime | None = None
    profile: InstanceOf[ModeloWorkProfile] | None = None
    operation: InstanceOf[PinnedAuthorityOperation] = Field(exclude=True, repr=False)
    """Caller-owned generation lease; transient and excluded from serialization."""

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate form-coded M210 tipo-de-renta width against ``authority``."""
        selected = require_explicit_authority(authority, subject="CalculationSourceContext")
        require_form_width_for(self.m210_official_tipo_renta_code, "m210.tipo_renta_digits", authority=selected)
        return self


#: Cap on a diagnostic's operator-facing message.
DIAGNOSTIC_MESSAGE_MAX_LENGTH: Final[int] = 512

#: The message annotation: elides rather than refusing.
#:
#: These are NON-BLOCKING advisories, and refusing one turns it into a blocking
#: failure -- the model raises, ``calculate`` exits with a raw validation error,
#: and the filing stops at exactly the moment the advisory had something to say.
#: That is strictly worse than the advisory being shortened, so the cap is
#: enforced by cutting rather than by raising. See
#: :func:`~core.prose_elision.ElidedProse` for why the cap is a property of the
#: type rather than of each call site.
_DiagnosticMessage = Annotated[str, ElidedProse(DIAGNOSTIC_MESSAGE_MAX_LENGTH)]

#: Cap on a diagnostic's operator-facing remedy.
#:
#: Bounded like every other string on this model, but bounded to REFUSE where
#: ``message`` is bounded to elide, and the asymmetry is deliberate. A message
#: interpolates the taxpayer's own data, so its length is a property of the
#: household and a filer with many descendants must never be the one whose
#: advisory turns into a blocking error. A remedy is fixed prose naming a
#: command: its length is a property of what the author typed, so an overrun is
#: an authoring mistake that should surface loudly at authoring time rather than
#: be silently cut in front of an operator. Any remedy that ever does
#: interpolate taxpayer data must move to an eliding bound instead.
DIAGNOSTIC_REMEDY_MAX_LENGTH: Final[int] = 512


class CalculationSourceRow(BaseModel):
    """The one ledger row or document a per-row diagnostic is about, as a person recognises it.

    A row is named by its number where it has one (an invoice), else by its
    date and amount (a movement). Internal ids never name a row to a person, so
    several diagnostics that say the same about different rows can be shown as
    one advisory listing the rows it concerns.
    """

    model_config = STRICT_FROZEN_CONFIG

    number: str | None = Field(default=None, min_length=1, max_length=64)
    on: date | None = None
    amount: str | None = Field(default=None, min_length=1, max_length=64)
    """The amount as its canonical decimal text, so it travels unchanged."""

    @field_validator("amount")
    @classmethod
    def _canonical_amount(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                canonical = format(Decimal(value), "f")
            except InvalidOperation as error:
                raise ValueError("a diagnostic row amount is decimal text") from error
            if canonical != value:
                raise ValueError("a diagnostic row amount is canonical decimal text")
        return value

    @model_validator(mode="after")
    def _named(self) -> Self:
        if self.number is None and self.on is None and self.amount is None:
            raise ValueError("a diagnostic row is named by its number, its date or its amount")
        return self

    @classmethod
    def movement(cls, on: date, amount: Decimal) -> Self:
        """Name a ledger movement by its date and amount."""
        return cls(on=on, amount=format(amount, "f"))


class CalculationSourceDiagnostic(BaseModel):
    """Diagnostic emitted while resolving source-backed calculation values."""

    model_config = STRICT_FROZEN_CONFIG

    reason: CalculationSourceDiagnosticReason
    source_kind: str = Field(min_length=1, max_length=64)
    binding_source: BindingSourceKind | None = None
    """Canonical binding source when ``source_kind`` names one; ``None`` for advisory categories."""
    message: _DiagnosticMessage
    message_language: OutputLanguage | None = None
    """The language ``message`` is operator prose in, when its resolver worded it for the filer.

    ``None`` where the message is a technical account: a binding or resolver
    named by its identifier, a sanitized marker, or prose a reader in another
    language could not read. A frontend that draws the message beside the
    catalogue's own sentence draws it only in this language.
    """
    remedy: str | None = Field(default=None, min_length=1, max_length=DIAGNOSTIC_REMEDY_MAX_LENGTH)
    """What the operator should DO about it, carried apart from what happened.

    Separated because the two are read at different moments and bounded against
    different pressures. ``message`` states the problem and is the part whose
    length scales with taxpayer data -- a household's worth of interpolated
    descendant paths lands there -- while the remedy is fixed prose naming a
    command. Fusing them made the fixed half compete for room against the
    variable half, so the filers with the most at stake were the ones whose
    remedy got cut.

    Projected as the advisory's operator remedy at the CLI boundary. ``None``
    where the advisory discloses a state with no action attached to it."""
    resolver_id: str | None = Field(default=None, min_length=1, max_length=128)
    source_ref: str | None = Field(default=None, min_length=1, max_length=256)
    fact: CalculationNoteFact | None = None
    """What this diagnostic says about its own subject, in catalogue words; ``None`` when its reason says it all."""
    element_names: tuple[tuple[str, str], ...] = ()
    """The current name of each element ``fact`` speaks of, read for showing and never persisted."""
    binding_id: BindingId | None = None
    relation_id: RelationId | None = None
    relation_ids: tuple[RelationId, ...] = ()
    """Every relation this ONE diagnostic speaks for, when it groups several.

    A diagnostic naming a missing source filing is about the FILING, not
    about any one relation reading it — Modelo 190's ten annual-summary
    relations sourcing the same absent Modelo 111 return are ten symptoms of
    one cause, and reporting them as ten separate advisories trains an
    operator to stop reading the channel. :attr:`relation_id` stays populated
    with the lowest sorted member for a caller that only ever consulted the
    singular field before this one existed; this field is the FULL
    machine-readable set the grouped advisory actually covers. Empty for a
    diagnostic that was never about more than one relation to begin with —
    absence means "nothing to add beyond `relation_id`", not "unknown".
    """
    casilla_id: CasillaId | None = None
    legal_refs: tuple[LegalRefId, ...] = ()
    """Registry legal references grounding the subject this advisory speaks about.

    Empty on an advisory whose subject is a mechanism rather than a regulated
    value -- a degraded store, a duplicate owner -- and populated by READING the
    grounding off the registry definitions the advisory already resolved, never
    by restating an article in this layer. An advisory about a casilla carries
    that casilla's own refs (and its binding's, where a binding is the subject),
    at parity with the provenance channel beside it: an operator asked to act on
    a regulated figure needs the provision that establishes it, and prose in
    ``message`` is not a field a machine consumer can route on.

    This is the CASILLA-DERIVED path: the subject is the casilla's (or its
    binding's) own computation, and the refs are read off a registry object the
    advisory already holds, never minted here. For an advisory whose subject is
    instead a rule the advisory itself is asserting -- an eligibility condition
    governing one of the casilla's INPUTS, which the casilla's own refs do not
    describe -- use :attr:`asserted_legal_refs`, not this field. Reading a
    casilla's whole-article refs onto a claim about one apartado of it produces a
    ref coarser than the claim, which is worse than no ref at all: it looks
    corroborated and is not.
    """
    source_refs: tuple[SourceRefId, ...] = ()
    """Official AEAT source references grounding this advisory's subject.

    The ``source_refs`` half of the pair above, carried for the same reason and
    populated from the same registry definitions. Casilla-derived, at parity
    with :attr:`legal_refs`.
    """
    asserted_legal_refs: tuple[LegalRefId, ...] = ()
    """Legal-catalogue ids the advisory asserts ITSELF, distinct from any casilla.

    The ADVISORY-ASSERTED path, not a replacement for :attr:`legal_refs` and not
    replaced by it -- the two coexist because they answer different questions.
    ``legal_refs`` describes what establishes the casilla the advisory happens
    to be about; this field describes the provision the advisory's own MESSAGE
    is a claim about, which is what a message such as "Art. 61 norma 1 halves
    this" or an eligibility-rule disclosure asserts. That claim is a property of
    the advisory, not of the casilla it addresses, and a casilla's whole-article
    refs are frequently coarser than it.

    Every id here is validated at registry build to resolve to a
    :class:`~domain.calculations.registry.schema_references.LegalReference` catalogue entry --
    the check a prose-only message could never carry. Declaring an id here is a
    TAX REVIEW against the provision the message states, never a mechanical
    derivation from a casilla or binding already in hand: copying the
    :attr:`legal_refs` construction pattern (reading a casilla's or binding's own
    refs) onto this field reproduces exactly the coarse-ref defect this field
    exists to avoid.
    """
    out_of_window_count: int | None = Field(default=None, ge=1)
    out_of_window_min_filing_date: date | None = None
    out_of_window_max_filing_date: date | None = None
    value_outcome: BindingValueOutcome | None = None
    """The resolver's stated outcome for a capped value; set only on ``advisory_binding_value``."""
    disagreement: SourceDisagreementFact | None = None
    """Every source's value for one figure and which one the calculation used, when two sources disagree."""
    row: CalculationSourceRow | None = None
    """The ledger row or document this diagnostic is about, when it is about exactly one."""

    @model_validator(mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _set_binding_source(cls, value: object) -> object:
        return _infer_binding_source(value)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_out_of_window_summary(self) -> Self:
        count = self.out_of_window_count
        min_filing_date = self.out_of_window_min_filing_date
        max_filing_date = self.out_of_window_max_filing_date
        if count is None and min_filing_date is None and max_filing_date is None:
            return self
        if count is None or min_filing_date is None or max_filing_date is None:
            raise SourceMeshError("aggregation.source_mesh.errors.out_of_window_summary_incomplete")
        if max_filing_date < min_filing_date:
            raise SourceMeshError("aggregation.source_mesh.errors.out_of_window_summary_date_span_invalid")
        return self


def out_of_window_summary_message(
    *,
    count: int,
    min_filing_date: date,
    max_filing_date: date,
) -> str:
    """Return the standard source-diagnostic message for summarized period exclusions."""
    return (
        f"{count} ledger transaction(s) have filing dates outside the requested period "
        f"({min_filing_date.isoformat()}..{max_filing_date.isoformat()}); "
        "excluded by period before classification"
    )


def out_of_window_summary_source_diagnostic(
    *,
    source_kind: str,
    resolver_id: str,
    count: int,
    min_filing_date: date,
    max_filing_date: date,
) -> CalculationSourceDiagnostic:
    """Build one structured source diagnostic for summarized ``OUTSIDE_PERIOD`` rows.

    The rows belong to another period, so nothing this declaration needs is
    missing: the note says how many rows were left out and the dates they carry,
    for a filer whose row was dated wrongly to find it in their records.
    """
    return CalculationSourceDiagnostic(
        reason="ledger_rows_outside_period",
        source_kind=source_kind,
        resolver_id=resolver_id,
        message=out_of_window_summary_message(
            count=count,
            min_filing_date=min_filing_date,
            max_filing_date=max_filing_date,
        ),
        fact=CalculationNoteFact.of(
            CalculationNoteSentence.LEDGER_ROWS_OUTSIDE_PERIOD,
            count=count,
            start=min_filing_date.isoformat(),
            end=max_filing_date.isoformat(),
        ),
        out_of_window_count=count,
        out_of_window_min_filing_date=min_filing_date,
        out_of_window_max_filing_date=max_filing_date,
    )


class CalculationSourceProvenance(BaseModel):
    """One primary or contributing node in a resolver-owned provenance graph."""

    model_config = STRICT_FROZEN_CONFIG

    resolver_id: str = Field(min_length=1, max_length=128)
    resolved_binding_source: BindingSourceKind
    contributor_source_kind: str = Field(min_length=1, max_length=64)
    contributor_binding_source: BindingSourceKind | None
    lineage_role: CalculationSourceLineageRole
    source_ref: str = Field(min_length=1, max_length=256)
    parent_source_ref: str | None = Field(min_length=1, max_length=256)
    fingerprint: str | None = Field(default=None, min_length=1, max_length=256)
    #: The class of terminal fact this node actually rests on, as the resolver
    #: that produced it knows it. This is the runtime half of the pair the
    #: authored (or registration-derived) terminal-origin expectation forms:
    #: without it, "the value resolved" and "the value resolved from where the
    #: declaration said" are the same observation. ``None`` is reserved for a
    #: mesh-only source that no provider registration covers -- it states that
    #: no expectation exists to audit against, never that the origin is unknown.
    terminal_origin: TerminalOriginClass | None = None
    relation_id: RelationId | None = None
    source_modelo: ModeloId | None = None
    source_filing_year: FilingYear | None = None
    source_periods: tuple[str, ...] = ()
    source_casilla_ids: tuple[CasillaId, ...] = ()
    legal_refs: tuple[LegalRefId, ...] = ()
    source_refs: tuple[SourceRefId, ...] = ()
    #: The registry's declared dependency treatment for this carry, empty when the
    #: revision declares none. A ``factual_evidence`` carry is a fact to reconcile
    #: against rather than a figure that settles the return, and a consumer must be
    #: able to tell it from a ``direct_annual_settlement`` one. Carried here rather
    #: than gated here: the value is NOT withheld, because a taxpayer is entitled to
    #: a suffered retención and dropping it silently is an over-declaration. Empty
    #: means the revision declared no treatment, which is not the same as any
    #: particular one and must never be read as one.
    dependency_treatment: str = ""

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_coherent_lineage(self) -> CalculationSourceProvenance:
        try:
            contributor_kind = BindingSourceKind(self.contributor_source_kind)
        except ValueError:
            contributor_kind = None
        if self.contributor_binding_source is None:
            if contributor_kind is not None:
                raise SourceMeshError("aggregation.source_mesh.errors.provenance_binding_source_missing")
        elif contributor_kind is not self.contributor_binding_source:
            raise SourceMeshError("aggregation.source_mesh.errors.provenance_binding_source_mismatch")
        if self.lineage_role is CalculationSourceLineageRole.PRIMARY:
            if self.parent_source_ref is not None:
                raise SourceMeshError("aggregation.source_mesh.errors.provenance_primary_has_parent")
        elif self.parent_source_ref is None:
            raise SourceMeshError("aggregation.source_mesh.errors.provenance_contributor_missing_parent")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _relation_provenance_is_complete(self) -> CalculationSourceProvenance:
        if self.relation_id is None:
            return self
        if (
            self.source_modelo is None
            or self.source_filing_year is None
            or not self.source_periods
            or not self.source_casilla_ids
            or not self.legal_refs
            or not self.source_refs
        ):
            raise SourceMeshError("aggregation.source_mesh.errors.relation_provenance_incomplete")
        return self


class BorradorSourceProvenance(BaseModel):
    """Typed borrador-snapshot provenance carried on a source resolution.

    The AEAT borrador snapshot is the one source whose downstream consumer
    (``persist_calculation_revision``) needs more than the generic
    :class:`CalculationSourceProvenance` row: it persists the originating
    ``borrador_snapshot_id`` and the sorted ``bindings_sourced_from_borrador``
    trace onto the :class:`CalculationRevision`. Carrying that as ONE typed
    sub-model keeps the generic :class:`CalculationSourceResolution` envelope
    from accreting per-source named fields while preserving the trace as typed
    data the call site reads directly -- never by parsing the
    ``borrador:{id}:binding:{bid}`` provenance ``source_ref`` strings.
    """

    model_config = STRICT_FROZEN_CONFIG

    snapshot_id: SnapshotId
    bindings_sourced: tuple[BindingId, ...] = Field(default_factory=tuple)


def _primary_provenance_refs(provenance: Sequence[CalculationSourceProvenance]) -> tuple[str, ...]:
    """Collect the source references that may parent contributor nodes."""
    return tuple(row.source_ref for row in provenance if row.lineage_role is CalculationSourceLineageRole.PRIMARY)


def _require_unique_primary_provenance_refs(primary_refs: Sequence[str]) -> None:
    """Reject an ambiguous provenance graph with more than one primary copy."""
    if len(primary_refs) != len(set(primary_refs)):
        raise SourceMeshError("aggregation.source_mesh.errors.provenance_primary_ref_ambiguous")


def _require_contributor_provenance_parents(
    provenance: Sequence[CalculationSourceProvenance],
    primary_refs: Sequence[str],
) -> None:
    """Reject contributors whose parent is not one of this resolution's primaries."""
    primary_ref_set = frozenset(primary_refs)
    if any(
        row.parent_source_ref not in primary_ref_set
        for row in provenance
        if row.lineage_role is CalculationSourceLineageRole.CONTRIBUTOR
    ):
        raise SourceMeshError("aggregation.source_mesh.errors.provenance_contributor_parent_missing")


def _validate_provenance_resolver_ids(
    provenance: Sequence[CalculationSourceProvenance],
    resolver_id: str | CompositeSourceResolverId,
) -> None:
    """Enforce resolver identity unless this is a deliberately composite result."""
    if isinstance(resolver_id, CompositeSourceResolverId):
        return
    if resolver_id in set(CompositeSourceResolverId):
        raise SourceMeshError("aggregation.source_mesh.errors.reserved_composite_resolver_id")
    mismatched = tuple(row.resolver_id for row in provenance if row.resolver_id != resolver_id)
    if mismatched:
        raise SourceMeshError("aggregation.source_mesh.errors.provenance_resolver_mismatch")


class CalculationSourceResolution(BaseModel):
    """Resolved values and provenance returned by one source resolver."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    resolver_id: str | CompositeSourceResolverId = Field(min_length=1, max_length=128)
    owned_sources: tuple[BindingSourceKind, ...] = Field(default_factory=tuple)
    binding_values: Mapping[BindingId, Decimal] = Field(default_factory=dict)
    enum_binding_values: Mapping[BindingId, str] = Field(default_factory=dict)
    date_binding_values: Mapping[BindingId, date] = Field(default_factory=dict)
    boolean_binding_values: Mapping[BindingId, bool] = Field(default_factory=dict)
    """Truth values for bindings whose value contract declares the boolean channel.

    Its own channel rather than a ``Decimal("1")``/``Decimal("0")`` pair on
    ``binding_values``, because the two readings a collapsed encoding produces
    are not the same fact: "this taxpayer holds no right to the mínimo por
    descendientes" and "this taxpayer's figure is zero euros" arrive
    indistinguishable, and the second is a filing-grade amount the first never
    asserted. A binding whose contract declares
    :attr:`~domain.calculations.registry.binding_value_contract.BindingValueChannel.BOOLEAN` travels
    here or it does not travel; a Decimal arriving for that contract, or a truth
    value arriving on the Decimal channel, is refused rather than coerced.
    """
    row_binding_values: Mapping[RowBindingKey, RowBindingValue] = Field(default_factory=_empty_row_binding_values)
    row_source_identities: Mapping[RowBindingKey, RowSourceIdentity] = Field(
        default_factory=empty_row_source_identities,
        exclude=True,
        repr=False,
    )
    closed_record_row_sets: tuple[ClosedRecordRowSet, ...] = Field(default=(), exclude=True, repr=False)
    row_casilla_values: Mapping[RowCasillaKey, Decimal] = Field(default_factory=empty_row_casilla_values)
    row_casilla_provenance: Mapping[RowCasillaKey, DirectRowMaterializationProvenance] = Field(
        default_factory=empty_row_casilla_provenance,
        exclude=True,
        repr=False,
    )
    relation_values: Mapping[RelationId, Decimal] = Field(default_factory=dict)
    unresolved_relation_ids: tuple[RelationId, ...] = Field(default_factory=tuple)
    unresolved_binding_ids: tuple[BindingId, ...] = Field(default_factory=tuple)
    inapplicable_binding_ids: tuple[BindingId, ...] = Field(default_factory=tuple)
    """Bindings this resolver owns that the filer's typed profile places outside the filing.

    Each also stays in ``unresolved_binding_ids`` when it has no value, so the
    engine treats it as absent exactly as before. What this channel adds is the
    resolver's statement of WHY it is absent: the source does not apply to this
    filer (a salaried filer has no activity inventory; a regime-general filer
    has no simplified-regime summary), so no diagnostic reports it as a gap. A
    resolver that cannot establish inapplicability from typed profile facts
    leaves this empty, and the absence is reported as before.
    """
    bound_inputs_by_casilla_id: Mapping[CasillaId, Decimal] = Field(default_factory=dict)
    detail_rows: tuple[ModeloDetailRow, ...] = Field(default_factory=tuple)
    source_transaction_ids: Sequence[str] = Field(default_factory=tuple)
    # Typed borrador provenance. Carried only by the borrador resolution
    # (``Modelo100BorradorSourceResolver``); ``merge_source_resolutions``
    # preserves it onto the merged result so the calculate call site reads the
    # snapshot id and sourced-binding set as TYPED data and hands them to
    # ``persist_calculation_revision``. ``None`` for every other resolver.
    borrador_provenance: BorradorSourceProvenance | None = None
    # The persisted cross-model annual-summary input is a single frozen carrier,
    # not a binding channel.  It remains separate so a later persistence layer
    # cannot reconstruct it from scalar values or provenance strings.
    m303_regimen_simplificado_annual_summary_handoff: M303RegimenSimplificadoAnnualSummaryHandoff | None = None
    profile_read_fingerprint: ProfileReadFingerprint | None = Field(default=None, exclude=True, repr=False)
    """The profile facts this resolution read, with a digest of each; stated only by the profile resolver.

    The calculation persists it on the revision so verification and export can
    tell whether a fact the casillas rest on was edited afterwards. Merging
    resolutions does not carry it: the calculation reads it from the profile tier.
    """
    diagnostics: tuple[CalculationSourceDiagnostic, ...] = Field(default_factory=tuple)
    provenance: tuple[CalculationSourceProvenance, ...] = Field(default_factory=tuple)
    value_outcomes: Mapping[BindingId, BindingValueOutcome] = Field(default_factory=dict)
    """What the resolver states about the rows each binding value rests on, where it can say.

    Only the resolver that read the rows can tell a zero from a window with
    nothing to sum apart from a zero whose rows carried the quantity, so it says
    which applies here and no consumer infers it from the amount. A binding with
    no entry has no stated outcome, which a capped value reads as withholding.
    A proven zero is refused for a binding whose value is not zero.
    """
    payment_year_binding_values: Mapping[BindingId, Decimal] = Field(default_factory=dict, exclude=True, repr=False)
    """Each declared-only retención binding's figure with its rows placed on the payer's payment date.

    Stated only for an accrual ejercicio, where a receipt can be imputed to one
    year and paid in another. A payer certifies the retención in the year it
    pays, so a payer-side cross-check compares with this figure, not with the
    value. It is never a binding value and never reaches a casilla.
    """
    instalment_basis_binding_values: Mapping[BindingId, Decimal] = Field(default_factory=dict, exclude=True, repr=False)
    """Each declared-only retención binding's figure as the year's last pago fraccionado would credit it.

    The year's rows are restated by their payment dates and tipo de actividad,
    so a cross-check against that filed pago fraccionado compares like with
    like. It is never a binding value and never reaches a casilla.
    """

    @field_validator("owned_sources", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_owned_sources(cls, value: object) -> object:
        """Hydrate known bare source-token strings to their :class:`BindingSourceKind` member.

        The model carries :data:`~core.models.STRICT_FROZEN_CONFIG` (``strict=True``),
        which disables string→enum coercion. Resolvers declare their owned source as a
        canonical token and may pass either the member or its bare string value; this
        before-validator maps each KNOWN bare string to its member (the
        ``BindingAggregation._coerce_op`` precedent in :mod:`core.aggregation`) so
        the field stays strictly typed while a known token still validates. A blank
        string raises :class:`SourceMeshError`; any other non-member value is left
        untouched for the strict field to reject with its standard enum error, so a
        genuine typo is still caught — without minting a new diagnostic locale key.
        """
        if not isinstance(value, (tuple, list)):
            return value
        coerced: list[object] = []
        for item in OBJECT_TUPLE_ADAPTER.validate_python(value):
            if isinstance(item, BindingSourceKind):
                coerced.append(item)
                continue
            if isinstance(item, str):
                stripped = item.strip()
                if not stripped:
                    raise SourceMeshError("aggregation.source_mesh.errors.owned_sources_blank")
                try:
                    coerced.append(BindingSourceKind(stripped))
                except ValueError:
                    # Unknown token: leave it for the strict typed field to reject.
                    coerced.append(item)
                continue
            coerced.append(item)
        return tuple(coerced)

    @field_validator("owned_sources")
    @classmethod
    @pydantic_validation_boundary
    def _owned_sources_are_unique(cls, value: tuple[BindingSourceKind, ...]) -> tuple[BindingSourceKind, ...]:
        # After the before-coercer, every item is a canonical BindingSourceKind member
        # (no blank/whitespace possible). Guard uniqueness and sort by the stable string
        # value so the carrier is deterministic, preserving members (never downgrading
        # them to bare str).
        if len(value) != len(set(value)):
            raise SourceMeshError("aggregation.source_mesh.errors.owned_sources_duplicate")
        return tuple(sorted(value, key=lambda source: source.value))

    @field_validator("binding_values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_binding_values(cls, value: Mapping[BindingId, Decimal]) -> Mapping[BindingId, Decimal]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("enum_binding_values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_enum_binding_values(cls, value: Mapping[BindingId, str]) -> Mapping[BindingId, str]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("date_binding_values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_date_binding_values(cls, value: Mapping[BindingId, date]) -> Mapping[BindingId, date]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("boolean_binding_values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_boolean_binding_values(cls, value: Mapping[BindingId, bool]) -> Mapping[BindingId, bool]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("row_binding_values", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_row_binding_values(cls, value: object) -> object:
        if isinstance(value, Mapping):
            return _ROW_BINDING_VALUES.validate_python(value)
        if not isinstance(value, (list, tuple)):
            return value
        items = OBJECT_TUPLE_ADAPTER.validate_python(value)
        rows = _list_form_rows(items)
        if rows is None:
            return items
        return index_unique_row_coordinates(
            (((row.get("binding_id"), row.get("row_index")), _list_form_row_binding_value(row)) for row in rows),
            duplicate=_duplicate_row_binding_coordinate,
        )

    @field_validator("row_binding_values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_row_binding_values(
        cls,
        value: Mapping[RowBindingKey, RowBindingValue],
    ) -> Mapping[RowBindingKey, RowBindingValue]:
        normalized: dict[RowBindingKey, RowBindingValue] = {}
        for (binding_id, row_index), row_value in value.items():
            if row_index < 1:
                raise SourceMeshError("aggregation.source_mesh.errors.row_binding_index_invalid")
            normalized[(binding_id, row_index)] = row_value
        return MappingProxyType(dict(sorted(normalized.items(), key=lambda item: (item[0][0], item[0][1]))))

    @field_validator("row_source_identities", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_row_source_identities(cls, value: object) -> object:
        if isinstance(value, Mapping):
            return _ROW_SOURCE_IDENTITIES.validate_python(value)
        if not isinstance(value, (list, tuple)):
            return value
        items = OBJECT_TUPLE_ADAPTER.validate_python(value)
        rows = _list_form_rows(items)
        if rows is None:
            return items
        return index_unique_row_coordinates(
            (
                (
                    (row.get("binding_id"), row.get("row_index")),
                    {
                        "source_kind": row.get("source_kind"),
                        "source_row_identity": row.get("source_row_identity"),
                        "fingerprint": row.get("fingerprint"),
                        "row_set_grouping": row.get("row_set_grouping"),
                    },
                )
                for row in rows
            ),
            duplicate=_duplicate_row_binding_coordinate,
        )

    @field_validator("row_source_identities")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_row_source_identities(
        cls,
        value: Mapping[RowBindingKey, RowSourceIdentity],
    ) -> Mapping[RowBindingKey, RowSourceIdentity]:
        normalized: dict[RowBindingKey, RowSourceIdentity] = {}
        for (binding_id, row_index), identity in value.items():
            if row_index < 1:
                raise SourceMeshError("aggregation.source_mesh.errors.row_binding_index_invalid")
            normalized[(binding_id, row_index)] = identity
        return MappingProxyType(dict(sorted(normalized.items(), key=lambda item: (item[0][0], item[0][1]))))

    @field_validator("row_casilla_values", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_row_casilla_values(cls, value: object) -> object:
        if isinstance(value, Mapping):
            return _ROW_CASILLA_VALUES.validate_python(value)
        if not isinstance(value, (list, tuple)):
            return value
        items = OBJECT_TUPLE_ADAPTER.validate_python(value)
        rows = _list_form_rows(items)
        if rows is None:
            return items
        return index_unique_row_coordinates(
            (((row.get("casilla_id"), row.get("row_index")), _list_form_row_casilla_value(row)) for row in rows),
            duplicate=_duplicate_row_casilla_coordinate,
        )

    @field_validator("row_casilla_values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_row_casilla_values(cls, value: Mapping[RowCasillaKey, Decimal]) -> Mapping[RowCasillaKey, Decimal]:
        normalized: dict[RowCasillaKey, Decimal] = {}
        for (casilla_id, row_index), row_value in value.items():
            if row_index < 1:
                raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_index_invalid")
            normalized[(casilla_id, row_index)] = row_value
        return MappingProxyType(dict(sorted(normalized.items(), key=lambda item: (item[0][0], item[0][1]))))

    @field_validator("row_casilla_provenance", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_row_casilla_provenance(cls, value: object) -> object:
        if isinstance(value, Mapping):
            return _ROW_CASILLA_PROVENANCE.validate_python(value)
        if not isinstance(value, (list, tuple)):
            return value
        items = OBJECT_TUPLE_ADAPTER.validate_python(value)
        rows = _list_form_rows(items)
        if rows is None:
            return items
        return index_unique_row_coordinates(
            (
                (
                    (row.get("casilla_id"), row.get("row_index")),
                    {
                        "source_binding_id": row.get("source_binding_id"),
                        "source_row_index": row.get("source_row_index"),
                        "source_identity": row.get("source_identity"),
                        "materialization_rule_id": row.get("materialization_rule_id"),
                        "materialization_rule_version": row.get("materialization_rule_version"),
                    },
                )
                for row in rows
            ),
            duplicate=_duplicate_row_casilla_coordinate,
        )

    @field_validator("row_casilla_provenance")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_row_casilla_provenance(
        cls,
        value: Mapping[RowCasillaKey, DirectRowMaterializationProvenance],
    ) -> Mapping[RowCasillaKey, DirectRowMaterializationProvenance]:
        normalized: dict[RowCasillaKey, DirectRowMaterializationProvenance] = {}
        for (casilla_id, row_index), provenance in value.items():
            if row_index < 1:
                raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_index_invalid")
            normalized[(casilla_id, row_index)] = provenance
        return MappingProxyType(dict(sorted(normalized.items(), key=lambda item: (item[0][0], item[0][1]))))

    @field_validator("relation_values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_relation_values(cls, value: Mapping[RelationId, Decimal]) -> Mapping[RelationId, Decimal]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("unresolved_relation_ids")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_unresolved_relation_ids(cls, value: tuple[RelationId, ...]) -> tuple[RelationId, ...]:
        normalized = tuple(item.strip() for item in value)
        if any(not item for item in normalized):
            raise SourceMeshError("aggregation.source_mesh.errors.unresolved_relation_ids_blank")
        if len(normalized) != len(set(normalized)):
            raise SourceMeshError("aggregation.source_mesh.errors.unresolved_relation_ids_duplicate")
        return tuple(sorted(normalized))

    @field_validator("unresolved_binding_ids")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_unresolved_binding_ids(cls, value: tuple[BindingId, ...]) -> tuple[BindingId, ...]:
        normalized = tuple(item.strip() for item in value)
        if any(not item for item in normalized):
            raise SourceMeshError("aggregation.source_mesh.errors.unresolved_binding_ids_blank")
        if len(normalized) != len(set(normalized)):
            raise SourceMeshError("aggregation.source_mesh.errors.unresolved_binding_ids_duplicate")
        return tuple(sorted(normalized))

    @field_validator("inapplicable_binding_ids")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_inapplicable_binding_ids(cls, value: tuple[BindingId, ...]) -> tuple[BindingId, ...]:
        return tuple(sorted(set(value)))

    @field_validator("bound_inputs_by_casilla_id")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_bound_inputs_by_casilla_id(cls, value: Mapping[CasillaId, Decimal]) -> Mapping[CasillaId, Decimal]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("source_transaction_ids")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_source_transaction_ids(cls, value: Sequence[str]) -> tuple[str, ...]:
        normalized = tuple(item.strip() for item in value)
        if any(not item for item in normalized):
            raise SourceMeshError("aggregation.source_mesh.errors.source_transaction_ids_blank")
        if len(normalized) != len(set(normalized)):
            raise SourceMeshError("aggregation.source_mesh.errors.source_transaction_ids_duplicate")
        return tuple(sorted(normalized))

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _closed_record_rows_agree_with_values(self) -> CalculationSourceResolution:
        supplied = (
            set(self.binding_values)
            | set(self.enum_binding_values)
            | set(self.date_binding_values)
            | set(self.boolean_binding_values)
            | {binding_id for binding_id, _ in self.row_binding_values}
        )
        try:
            validate_closed_record_row_sets(self.closed_record_row_sets, supplied_binding_ids=supplied)
        except ValueError as exc:
            raise SourceMeshError("aggregation.source_mesh.errors.closed_record_rows_conflict") from exc
        for row_set in self.closed_record_row_sets:
            if row_set.source_kind not in self.owned_sources or any(
                diagnostic.binding_source is row_set.source_kind
                and diagnostic.reason in ("storage_degraded", "unrouted_observation")
                for diagnostic in self.diagnostics
            ):
                raise SourceMeshError("aggregation.source_mesh.errors.closed_record_rows_unadmitted")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _row_source_identities_have_row_values(self) -> CalculationSourceResolution:
        """Refuse orphan identities while row producers migrate independently.

        Existing row producers remain outside this new identity-bearing contract
        until their own source-specific migration is adjudicated. Every identity
        coordinate must already carry a row value; source-specific cohort gates
        own any stronger completeness requirement.
        """
        if not set(self.row_source_identities).issubset(self.row_binding_values):
            raise SourceMeshError("aggregation.source_mesh.errors.row_source_identity_coordinate_mismatch")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _row_casillas_are_an_exact_direct_materialization(self) -> CalculationSourceResolution:
        if set(self.row_casilla_values) != set(self.row_casilla_provenance):
            raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_provenance_coordinate_mismatch")
        for (casilla_id, casilla_row_index), provenance in self.row_casilla_provenance.items():
            source_key = (provenance.source_binding_id, provenance.source_row_index)
            source_value = self.row_binding_values.get(source_key)
            source_identity = self.row_source_identities.get(source_key)
            if source_value is None or source_identity is None:
                raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_source_coordinate_missing")
            if casilla_row_index != provenance.source_row_index:
                raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_row_index_mismatch")
            if (
                not isinstance(source_value, Decimal)
                or self.row_casilla_values[(casilla_id, casilla_row_index)] != source_value
            ):
                raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_source_value_mismatch")
            if provenance.source_identity != source_identity:
                raise SourceMeshError("aggregation.source_mesh.errors.row_casilla_source_identity_mismatch")
        return self

    @field_validator("value_outcomes")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_value_outcomes(
        cls, value: Mapping[BindingId, BindingValueOutcome]
    ) -> Mapping[BindingId, BindingValueOutcome]:
        return MappingProxyType(dict(value))

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _proven_zero_is_zero(self) -> CalculationSourceResolution:
        """Refuse a proven zero stated for a binding whose resolved value is not zero."""
        contradicted = sorted(
            binding_id
            for binding_id, outcome in self.value_outcomes.items()
            if outcome is BindingValueOutcome.PROVEN_ZERO
            and binding_id in self.binding_values
            and self.binding_values[binding_id] != 0
        )
        if contradicted:
            raise SourceMeshError("aggregation.source_mesh.errors.proven_zero_value_not_zero")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _provenance_names_its_producing_resolver(self) -> CalculationSourceResolution:
        primary_refs = _primary_provenance_refs(self.provenance)
        _require_unique_primary_provenance_refs(primary_refs)
        _require_contributor_provenance_parents(self.provenance, primary_refs)
        _validate_provenance_resolver_ids(self.provenance, self.resolver_id)
        return self

    @field_serializer("value_outcomes")
    def _serialize_value_outcomes(
        self, value: Mapping[BindingId, BindingValueOutcome]
    ) -> dict[BindingId, BindingValueOutcome]:
        return dict(value)

    @field_serializer("binding_values")
    def _serialize_binding_values(self, value: Mapping[BindingId, Decimal]) -> dict[BindingId, Decimal]:
        return dict(value)

    @field_serializer("enum_binding_values")
    def _serialize_enum_binding_values(self, value: Mapping[BindingId, str]) -> dict[BindingId, str]:
        return dict(value)

    @field_serializer("date_binding_values")
    def _serialize_date_binding_values(self, value: Mapping[BindingId, date]) -> dict[BindingId, date]:
        return dict(value)

    @field_serializer("boolean_binding_values")
    def _serialize_boolean_binding_values(self, value: Mapping[BindingId, bool]) -> dict[BindingId, bool]:
        return dict(value)

    @field_serializer("row_binding_values")
    def _serialize_row_binding_values(
        self,
        value: Mapping[RowBindingKey, RowBindingValue],
    ) -> tuple[dict[str, object], ...]:
        return tuple(
            {
                "binding_id": binding_id,
                "row_index": row_index,
                "value": row_value,
                "value_kind": "decimal" if isinstance(row_value, Decimal) else "text",
            }
            for (binding_id, row_index), row_value in value.items()
        )

    @field_serializer("row_casilla_values")
    def _serialize_row_casilla_values(
        self,
        value: Mapping[RowCasillaKey, Decimal],
    ) -> tuple[dict[str, object], ...]:
        return tuple(
            {"casilla_id": casilla_id, "row_index": row_index, "value": row_value}
            for (casilla_id, row_index), row_value in value.items()
        )

    @field_serializer("relation_values")
    def _serialize_relation_values(self, value: Mapping[RelationId, Decimal]) -> dict[RelationId, Decimal]:
        return dict(value)

    @field_serializer("unresolved_relation_ids")
    def _serialize_unresolved_relation_ids(self, value: tuple[RelationId, ...]) -> tuple[RelationId, ...]:
        return tuple(value)

    @field_serializer("unresolved_binding_ids")
    def _serialize_unresolved_binding_ids(self, value: tuple[BindingId, ...]) -> tuple[BindingId, ...]:
        return tuple(value)

    @field_serializer("bound_inputs_by_casilla_id")
    def _serialize_bound_inputs_by_casilla_id(self, value: Mapping[CasillaId, Decimal]) -> dict[CasillaId, Decimal]:
        return dict(value)

    @field_serializer("source_transaction_ids")
    def _serialize_source_transaction_ids(self, value: Sequence[str]) -> tuple[str, ...]:
        return tuple(value)


@runtime_checkable
class ModeloSourceResolver(Protocol):
    """Application port implemented by one calculation source adapter."""

    resolver_id: ClassVar[str] = ""
    """Stable class-level resolver identifier for registration and provenance."""

    owned_sources: ClassVar[tuple[BindingSourceKind, ...]] = ()
    """Class-level registry source ownership used by registration and instances."""

    def resolve(self, context: CalculationSourceContext) -> CalculationSourceResolution:
        """Resolve source-backed calculation values for ``context``.

        Returns a :class:`CalculationSourceResolution` carrying resolved
        binding values, provenance, and any source diagnostics.
        """
        ...
