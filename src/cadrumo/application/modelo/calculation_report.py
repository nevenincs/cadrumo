"""The typed calculation report one sealed modelo revision produces.

A calculation report is the local, human- and machine-readable record of what a
verified or filed calculation revision holds: header facts that identify the
revision, the taxpayer and the authority it was calculated against, what the
calculation rests on, then one row per casilla the revision carries, in the
order the official form prints them.

The report carries two readings of each fact. The machine reading -- ids,
digests, registry tokens -- lives in the canonical JSON the summary PDF embeds,
where only software reads it. The person's reading -- the served label, the
heading of the form part that shows the box, the value already worded, the
sources by date and invoice number -- is decided here too, once, so the CSV and
the PDF page only lay those words out and a verifier holding nothing but the
file can re-derive them.

This module is the single place that decides what a report contains. A
serialiser renders the report and adds nothing of its own, so two formats of the
same revision cannot disagree, and a later format needs no new content decision.
The one canonical byte spelling of a report is
:meth:`ModeloCalculationReport.canonical_bytes`, and
:attr:`ModeloCalculationReport.report_sha256` is the digest over exactly those
bytes -- not over a re-encoding of them -- so a consumer that embeds the
machine-readable form embeds what the digest describes.

Three value states stay distinct on every row, because collapsing any pair of
them into a figure would misstate a return: a measured value (including a proven
zero), an absent value the revision never realised, and a value the registry
proved does not apply to this period. Every row also carries a role, so a reader
can tell an operator input from a derived figure, a settlement subtotal and the
declaration's result without consulting the registry.

Two kinds of identity are treated as opposites here. The TAXPAYER'S own NIF and
name are shown in full: the report is the operator's record of their own
declaration, and a masked identity would leave its reader unable to tell
whose return they are reading. A THIRD PARTY's identity is never shown: a source
reference can name a perceptor, so every reference is carried as a keyed digest
(:mod:`cadrumo.application.modelo.calculation_report_provenance_key`).

Casilla labels are the labels the workbench serves in the report's language,
falling back to the registry's official wording where no translation exists. A
box whose value the official design fixes, such as a printed tipo, shows the
design's figure, as the workbench does.

See Also:
    :func:`~cadrumo.application.modelo.work_review.build_modelo_work_review_casillas`:
        The canonical row assembly this builder projects.
    :mod:`cadrumo.application.modelo.calculation_report_document`:
        Serialises a report into the operator's chosen document format.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from ...core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ...core.casilla_id import CasillaId
from ...core.errors.hierarchy import CadrumoError, TerminalPreconditionErrorMixin, pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.filing_year import FilingYear
from ...core.hashing import canonical_json_bytes, sha256_hex
from ...core.hex import Hex16Str
from ...core.i18n.render import lookup_translation
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import (
    CalculationRevisionId,
    FilingRecordId,
    VerificationReportId,
    WorkUnitId,
)
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.utc import UtcInstant
from ...domain.calculations.registry.ids import FormulaId, LegalRefId, SourceRefId
from ...domain.calculations.registry.schema_input_kind import InputKind
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.filing.schema import ModeloScalar, ModeloValueKind
from ...domain.filing.software_identity import AeatSoftwareIdentityGrade
from ...domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from ...domain.modelos.calculation_revision_sources import CalculationSourceRef
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.credit_resolution import CreditResolutionRecord
from ...domain.modelos.verification_report import VerificationCompletenessStatus
from ...domain.modelos.work_unit import WorkUnit
from .calculation_note_gate import SOURCE_DISAGREEMENT_FINDING_ID_LENGTH
from .disagreement_words import disagreement_value_text, sources_words, value_words
from .edit_value_grammar import ratio_unit
from .refusal_door_verdicts import registry_defect_verdict
from .settlement_casilla import DECLARATION_RESULT_SEMANTIC_ROLES, SETTLEMENT_SEMANTIC_ROLES
from .value_presentation import format_casilla_value
from .work_form_scalar_values import holds_zero
from .work_review import ModeloWorkReviewCasilla

if TYPE_CHECKING:
    from .calculation_report_form import ReportFormReading
    from .calculation_report_provenance_key import CalculationReportProvenanceKey

CALCULATION_REPORT_NOTICE_LOCALE_KEY: Final[str] = "application.modelo.calculation_report.local_calculation_notice"
"""Locale key of the statement every calculation report carries about what it is.

Owned here rather than by a serialiser so both formats state the same thing, and
read from the catalogue rather than hard-coded so the statement is in the
report's own language.
"""

VALUE_NOT_APPLICABLE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.value_not_applicable"
SECTION_UNNAMED_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.section_unnamed"
SECTION_OFF_FORM_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.section_off_form"
RESOLUTION_LABEL_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.resolution_label"
RESOLUTION_OTHER_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.resolution_other"

CALCULATION_REPORT_CONTENT_VERSION: Final[int] = 2
"""Version of the canonical payload shape.

Part of the digest input, so a later change to which facts the canonical form
covers cannot silently produce the same digest for a different report. Only the
current version is produced or verified.
"""


class CalculationReportNoticeUnavailableError(TerminalPreconditionErrorMixin[object], CadrumoError):
    """The catalogue carries no local-calculation statement for the report.

    A refusal rather than a blank or a humanised key: the statement is what tells
    a reader the artefact is not AEAT evidence, and a report that cannot make it
    must not be produced.
    """


class CalculationSummaryChromeUnavailableError(TerminalPreconditionErrorMixin[object], CadrumoError):
    """The catalogue carries no text for a string the report must state.

    Refused rather than rendered with a humanised key: a report whose headings,
    value words or state labels are missing would misstate what it is.
    """


class CalculationReportValueState(StrEnum):
    """Whether a reported casilla carries a figure, and why when it does not.

    Attributes:
        VALUE: The revision realised a figure for the casilla. A proven zero is
            a value and uses this state; it is not an absence.
        ABSENT: The revision carries no observation for the casilla, so no figure
            exists for it. Nothing is claimed about whether one should.
        NOT_APPLICABLE: The revision realised the casilla as absent by design --
            its declared binding produced no source anchor for this period, so
            the registry proved the casilla does not apply here.
    """

    VALUE = "value"
    ABSENT = "absent"
    NOT_APPLICABLE = "not_applicable"


class CalculationReportRowRole(StrEnum):
    """What one reported row does in the declaration.

    Derived from the registry's declared ``input_kind`` and ``semantic_role`` and
    from nothing else: never from a casilla number, a position, or a label that
    reads like a total. The set is total over
    :class:`~cadrumo.domain.calculations.registry.schema_input_kind.InputKind`, so
    every row has exactly one role and none is guessed.

    Attributes:
        INPUT: A figure supplied to the calculation, by the operator or by a
            resolved binding.
        COMPUTED: A registry formula derived it from other rows.
        SUBTOTAL: A settlement-chain figure short of the declaration's result --
            the liquidación cell an operator reads on the way to the total.
        RESULT: The figure the declaration settles.
        INFORMATIONAL: Declared informational: reported but outside the
            settlement arithmetic.
        PROJECTION_ONLY: Declared for projection only, so it reaches the filed
            artefact without taking part in the calculation.
    """

    INPUT = "input"
    COMPUTED = "computed"
    SUBTOTAL = "subtotal"
    RESULT = "result"
    INFORMATIONAL = "informational"
    PROJECTION_ONLY = "projection_only"


_ROLE_BY_INPUT_KIND: Final[Mapping[InputKind, CalculationReportRowRole]] = MappingProxyType(
    {
        InputKind.MANUAL: CalculationReportRowRole.INPUT,
        InputKind.BOUND: CalculationReportRowRole.INPUT,
        InputKind.COMPUTED: CalculationReportRowRole.COMPUTED,
        InputKind.INFORMATIONAL: CalculationReportRowRole.INFORMATIONAL,
        InputKind.PROJECTION_ONLY: CalculationReportRowRole.PROJECTION_ONLY,
    },
)
"""The role every declared input kind maps to, absent a settlement role.

A table rather than a chain of branches so an input kind with no role is a
missing enrolment the owning test detects, not a branch that quietly defaults.
"""


class ModeloCalculationReportSourceProvenance(BaseModel):
    """One resolver-level source trace the revision recorded for a casilla.

    The report-facing projection of
    :class:`~cadrumo.domain.modelos.calculation_revision_sources.CalculationSourceRef`,
    narrowed to what a reader needs in order to recognise the source object
    without learning who it belongs to: which resolver produced the row, the
    upstream taxonomy token it came from, a keyed digest of the reference to the
    source object, and the content digest of that object when the resolver
    produced one. Regulatory grounding is not repeated here -- the row that
    carries this trace already carries the casilla's own legal and source
    references.

    **A source reference can name a third party.** A retenciones resolver builds
    its reference from a perceptor's tax identifier, so the persisted trace for
    such a row carries a NIF belonging to somebody other than the filer. That
    value never reaches this model: ``source_ref_digest`` is the keyed digest the
    profile's derived provenance key produces, with only the reference's family
    left legible. The digesting happens at the builder, so every serialisation of
    a report inherits the property rather than each having to re-apply it.
    """

    model_config = STRICT_FROZEN_CONFIG

    resolver_id: str = Field(min_length=1, max_length=128)
    resolved_binding_source: BindingSourceKind
    contributor_source_kind: str = Field(min_length=1, max_length=64)
    lineage_role: CalculationSourceLineageRole
    #: ``<family>:hmac-sha256:<hex>`` over the persisted reference.
    source_ref_digest: str = Field(min_length=1, max_length=256)
    #: ``sha256:<hex>`` or ``hmac-sha256:<hex>`` over the source object's content,
    #: or ``None`` when the resolver emitted a reference without a digest. Absence
    #: is carried as absence: it means the resolver recorded no content address,
    #: never that the object is unchanged.
    source_content_digest: str | None = Field(default=None, min_length=1, max_length=256)

    @classmethod
    def from_revision_source_ref(
        cls,
        source_ref: CalculationSourceRef,
        *,
        provenance_key: CalculationReportProvenanceKey,
    ) -> ModeloCalculationReportSourceProvenance:
        """Project one persisted revision source trace onto the report shape.

        The resolver identity and the taxonomy token are product vocabulary and
        pass through unchanged; the two free-form fields are digested.
        """
        return cls(
            resolver_id=source_ref.resolver_id,
            resolved_binding_source=source_ref.resolved_binding_source,
            contributor_source_kind=source_ref.contributor_source_kind,
            lineage_role=source_ref.lineage_role,
            source_ref_digest=provenance_key.reference_digest(source_ref.source_ref),
            source_content_digest=(
                None if source_ref.fingerprint is None else provenance_key.content_digest(source_ref.fingerprint)
            ),
        )


class ModeloCalculationReportRow(BaseModel):
    """One casilla of the reported revision, with its role, state and grounding.

    ``value`` is the typed scalar the revision realised and is ``None`` for
    every state but :attr:`CalculationReportValueState.VALUE`. A reader must
    read ``value_state`` first: a ``None`` value means "this row carries no
    figure", and which of the two reasons applies is the state's job to say.
    """

    model_config = STRICT_FROZEN_CONFIG

    casilla_id: CasillaId
    number: str = Field(min_length=1)
    #: The number the official form prints for the box, or ``None`` for a
    #: working figure the form does not print; a page shows this, never ``number``.
    printed_number: str | None
    section_path: tuple[str, ...]
    #: The heading of the official form part that prints the box, in the
    #: report's language; the rows a form does not place share one heading.
    section_heading: str = Field(min_length=1)
    #: The label the workbench serves for the box, in the report's language.
    label: str
    #: The row's value as a person reads it: a figure with the language's marks
    #: and unit, the words for a not-applicable value, or empty when the
    #: calculation holds none, as every export leaves a missing cell.
    value_text: str
    #: The official design fixes this box's value, as a printed tipo; ``value``
    #: is then the design's figure, not the engine's.
    fixed_by_design: bool = False
    #: The registry's declared role for the casilla, when it declares one. It is
    #: the evidence behind ``row_role`` and is carried so a reader can see what
    #: the classification rests on.
    semantic_role: str | None = None
    declared_input_kind: InputKind
    row_role: CalculationReportRowRole
    #: The registry formula that produced the value, or ``None`` for a row the
    #: operator or a binding supplied.
    formula_id: FormulaId | None = None
    realised_kind: ModeloValueKind
    value_state: CalculationReportValueState
    value: ModeloScalar
    legal_refs: tuple[LegalRefId, ...]
    source_refs: tuple[SourceRefId, ...]
    source_provenance: tuple[ModeloCalculationReportSourceProvenance, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _value_matches_its_state(self) -> ModeloCalculationReportRow:
        if self.value_state is CalculationReportValueState.VALUE:
            if self.value is None:
                raise ValueError("a value-bearing calculation report row cannot carry a null value")
            return self
        if self.value is not None:
            raise ValueError(
                f"a calculation report row in state {self.value_state.value!r} cannot carry a value",
            )
        return self


class ModeloCalculationReportSourceLine(BaseModel):
    """One movement or invoice the calculation rests on, as a person reads it."""

    model_config = STRICT_FROZEN_CONFIG

    date_text: str = Field(min_length=1)
    text: str = Field(min_length=1)


class ModeloCalculationReportSources(BaseModel):
    """What the calculation rests on, by date, in the report's language.

    ``movements`` are the ledger movements the revision's capture recorded;
    ``invoices`` the invoices an invoice-sourced calculation read. A return
    built from invoices has no movements by design, and the report says so in
    words rather than showing an empty capture. ``invoices_missing`` counts
    invoices the revision read that the catalogue no longer holds.
    """

    model_config = STRICT_FROZEN_CONFIG

    movements: tuple[ModeloCalculationReportSourceLine, ...] = ()
    invoices: tuple[ModeloCalculationReportSourceLine, ...] = ()
    invoices_missing: NonNegativeInt = 0


class ModeloCalculationReportHeader(BaseModel):
    """The facts that identify one calculation report and what produced it.

    Every field is a traceability coordinate or the report's own language rather
    than a presentation choice, so a later document format renders these facts
    without deciding anything.

    ``modelo``, ``filing_year`` and ``period`` are the filing coordinates the
    operator addressed; ``registry_snapshot_ref`` is the registry authority the
    revision was calculated against and is carried separately because the two
    can differ in the revision dimension -- a filing period may resolve to an
    authored revision of another year.

    ``taxpayer_tax_id`` and ``taxpayer_name`` are the filer's own identity, shown
    in full. ``verification_report_id`` and ``verification_outcome`` are present
    when a verification run decided this revision, ``filing_record_id`` when it
    was filed. ``ledger_filing_snapshot_fingerprint`` is the content address of
    the ledger state behind the revision when it carries one.
    ``software_identity_grade`` is the grade the filing file for this modelo would
    stamp into its envelope header, and is ``None`` when its layout reserves no
    such slot -- never a guess that one exists.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: ModeloCode
    filing_year: FilingYear
    period: Period
    #: Validated upstream by the profile identity boundary
    #: (``resolve_export_identity``), which is where a malformed identifier is
    #: refused; re-validating here would add a governed-facts scope requirement
    #: to a fact that is already proven.
    taxpayer_tax_id: str = Field(min_length=1, max_length=64)
    taxpayer_name: str = Field(min_length=1, max_length=256)
    calculation_revision_id: CalculationRevisionId
    calculation_revision_state: CalculationRevisionState
    work_unit_id: WorkUnitId
    verification_report_id: VerificationReportId | None = None
    verification_outcome: VerificationCompletenessStatus | None = None
    filing_record_id: FilingRecordId | None = None
    registry_snapshot_ref: RegistrySnapshotRef
    authority_logical_generation: ContentDigest
    ledger_filing_snapshot_fingerprint: ContentDigest | None = None
    software_identity_grade: AeatSoftwareIdentityGrade | None = None
    report_language: OutputLanguage
    exported_at: UtcInstant
    row_count: NonNegativeInt
    local_calculation_notice: str = Field(min_length=1)
    sources: ModeloCalculationReportSources = ModeloCalculationReportSources()


class ModeloCalculationReportResolutionSource(BaseModel):
    """One source of an accepted disagreement and what it stated."""

    model_config = STRICT_FROZEN_CONFIG

    role: str = Field(min_length=1)
    source_family: str = Field(min_length=1)
    value: str


class ModeloCalculationReportResolution(BaseModel):
    """One acceptance the operator had made of a source disagreement when the report was produced."""

    model_config = STRICT_FROZEN_CONFIG

    finding_id: Hex16Str
    box: str = Field(min_length=1)
    """The figure the sources disagreed on; the casilla for a credit."""
    sources: tuple[ModeloCalculationReportResolutionSource, ...] = Field(min_length=2)
    accepted_role: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    resolved_at: UtcInstant
    #: The figure in words: its casilla number and label, or a general name.
    subject: str = Field(min_length=1)
    #: The accepted value as the report's language writes it.
    accepted_text: str = Field(min_length=1)
    #: What each source stated, in words.
    sources_text: str = Field(min_length=1)


class ModeloCalculationReport(BaseModel):
    """One sealed revision's header facts, its casilla rows and the resolutions applied to it.

    Rows are in the order the official form prints them; boxes the form does not
    print follow in the registry's order.

    ``credit_resolutions`` lists each acceptance of a source disagreement that
    covered a finding of the revision when the report was produced. The report
    attests to those resolutions as of its production: a later revocation, or a
    resolution made afterwards, neither invalidates its signature or digest nor
    makes a verification of the document fail, because verification checks the
    document and not the current state of the resolutions. The section is left
    out of the canonical payload when empty, so a report that applies none has
    the bytes and the digest it had before the section existed.

    ``entered_casilla_ids`` are the boxes whose figure the filer typed for the
    calculation, so a reader can tell a figure the filer gave from one the
    calculation held without anyone entering it. Like the resolutions, it is
    left out of the canonical payload when empty.
    """

    model_config = STRICT_FROZEN_CONFIG

    header: ModeloCalculationReportHeader
    rows: tuple[ModeloCalculationReportRow, ...]
    credit_resolutions: tuple[ModeloCalculationReportResolution, ...] = ()
    entered_casilla_ids: tuple[CasillaId, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _row_count_describes_the_rows(self) -> ModeloCalculationReport:
        if self.header.row_count != len(self.rows):
            raise ValueError(
                f"calculation report row_count {self.header.row_count} does not match its {len(self.rows)} rows",
            )
        return self

    def canonical_payload(self) -> dict[str, object]:
        """Return the JSON-compatible payload the canonical bytes encode.

        ``model_dump(mode="json")`` renders every typed value -- Decimal, date,
        enum, period -- into its stable string form, so the payload holds no
        Python object whose encoding could vary.
        """
        payload: dict[str, object] = {
            "content_version": CALCULATION_REPORT_CONTENT_VERSION,
            "header": self.header.model_dump(mode="json"),
            "rows": [row.model_dump(mode="json") for row in self.rows],
        }
        if self.credit_resolutions:
            payload["credit_resolutions"] = [item.model_dump(mode="json") for item in self.credit_resolutions]
        if self.entered_casilla_ids:
            payload["entered_casilla_ids"] = list(self.entered_casilla_ids)
        return payload

    def canonical_bytes(self) -> bytes:
        """Return the report's canonical bytes: the exact input to its digest.

        Sorted keys, compact separators, UTF-8, defined once on the model so
        there is no second encoding of the same report. A consumer that embeds
        the machine-readable form embeds these bytes, so the digest a reader
        recomputes over what it received is the digest the builder published.
        """
        return canonical_json_bytes(self.canonical_payload())

    @property
    def report_sha256(self) -> ContentDigest:
        """SHA-256 over :meth:`canonical_bytes`.

        Derived rather than stored: a digest field on the record would have to be
        excluded from its own preimage, and a stored value that disagrees with
        the content it describes would then be constructible. Two builds from the
        same stored revision under the same authority generation, language and
        export instant produce the same bytes and therefore the same digest.
        """
        return sha256_hex(self.canonical_bytes())


def local_calculation_report_notice(language: OutputLanguage) -> str:
    """Return the local-calculation statement in ``language``.

    Spanish is the source language of every catalogue entry, so a language whose
    own value is absent falls back to Spanish rather than to a humanised key.
    Spanish absent as well is a refusal.

    Raises:
        CalculationReportNoticeUnavailableError: Neither the requested language
            nor Spanish carries the statement.
    """
    notice = lookup_translation(CALCULATION_REPORT_NOTICE_LOCALE_KEY, locale=language.value)
    if notice is None and language is not OutputLanguage.ES:
        notice = lookup_translation(CALCULATION_REPORT_NOTICE_LOCALE_KEY, locale=OutputLanguage.ES.value)
    if notice is None:
        raise CalculationReportNoticeUnavailableError(
            translated_message="application.modelo.errors.calculation_report_notice_unavailable",
            context={"report_language": language.value, "translation_key": CALCULATION_REPORT_NOTICE_LOCALE_KEY},
            precondition_verdict=registry_defect_verdict("calculation_report_notice_text"),
        )
    return notice


def calculation_report_row_role(
    *,
    declared_input_kind: InputKind,
    semantic_role: str | None,
) -> CalculationReportRowRole:
    """Classify one row's function from the registry's own declarations.

    A settlement role wins over the input kind, because the terminal liquidación
    cells are computed rows whose job is what a reader is looking for. The
    settlement roles come from
    :mod:`cadrumo.application.modelo.settlement_casilla`, which is the one place
    the product decides which casilla settles a declaration, so the report cannot
    name a different result row than the rest of the product does.

    Raises:
        ValueError: ``declared_input_kind`` has no enrolled role.
    """
    if semantic_role is not None:
        if semantic_role in DECLARATION_RESULT_SEMANTIC_ROLES:
            return CalculationReportRowRole.RESULT
        if semantic_role in SETTLEMENT_SEMANTIC_ROLES:
            return CalculationReportRowRole.SUBTOTAL
    role = _ROLE_BY_INPUT_KIND.get(declared_input_kind)
    if role is None:
        raise ValueError(f"declared input kind {declared_input_kind.value!r} has no calculation report row role")
    return role


def _row_value_state(row: ModeloWorkReviewCasilla) -> CalculationReportValueState:
    """Classify one review row into the report's three value states."""
    if row.realised_kind is ModeloValueKind.EMPTY:
        return CalculationReportValueState.ABSENT
    if row.absent_by_design:
        return CalculationReportValueState.NOT_APPLICABLE
    return CalculationReportValueState.VALUE


def report_catalogue_text(translation_key: str, language: OutputLanguage) -> str:
    """Return one catalogue string the report states, in ``language``; refuse a gap.

    Raises:
        CalculationSummaryChromeUnavailableError: The catalogue lacks the string.
    """
    value = lookup_translation(translation_key, locale=language.value)
    if value is None:
        raise CalculationSummaryChromeUnavailableError(
            translated_message="application.modelo.errors.calculation_summary_chrome_unavailable",
            context={"report_language": language.value, "translation_key": translation_key},
            precondition_verdict=registry_defect_verdict("calculation_summary_chrome_text"),
        )
    return value


def _source_provenance_by_casilla(
    revision: CalculationRevision,
    *,
    provenance_key: CalculationReportProvenanceKey,
) -> dict[CasillaId, tuple[ModeloCalculationReportSourceProvenance, ...]]:
    """Group the revision's source traces by the casilla each resolution feeds.

    A trace whose resolver recorded no casilla association is not attached to a
    row: the revision carries it as "not linked at resolution time", and
    spreading it across every row would claim a subject the resolver did not.
    """
    grouped: dict[CasillaId, list[ModeloCalculationReportSourceProvenance]] = {}
    for source_ref in revision.source_provenance:
        projected = ModeloCalculationReportSourceProvenance.from_revision_source_ref(
            source_ref,
            provenance_key=provenance_key,
        )
        for casilla_id in source_ref.source_casilla_ids:
            grouped.setdefault(casilla_id, []).append(projected)
    return {casilla_id: tuple(refs) for casilla_id, refs in grouped.items()}


def _value_text(
    row: ModeloWorkReviewCasilla,
    *,
    state: CalculationReportValueState,
    value: ModeloScalar,
    language: OutputLanguage,
) -> str:
    """The row's value as a person reads it, through the shared value presentation."""
    if state is CalculationReportValueState.NOT_APPLICABLE:
        return report_catalogue_text(VALUE_NOT_APPLICABLE_LOCALE_KEY, language)
    if state is CalculationReportValueState.ABSENT or value is None:
        return ""
    return casilla_value_words(value, row, language=language)


def casilla_value_words(
    value: Decimal | int | str | bool | date, row: ModeloWorkReviewCasilla, *, language: OutputLanguage
) -> str:
    """A box's figure as every export writes it: money as money, and a rate with its unit, such as ``4 %``."""
    maximum = None if row.constraints is None else row.constraints.max_value
    return format_casilla_value(
        value,
        data_type=row.data_type,
        language=language,
        ratio_unit=ratio_unit(row.data_type, maximum),
    )


def _report_rows(
    review_casillas: tuple[ModeloWorkReviewCasilla, ...],
    *,
    form: ReportFormReading,
    provenance: Mapping[CasillaId, tuple[ModeloCalculationReportSourceProvenance, ...]],
    language: OutputLanguage,
) -> tuple[ModeloCalculationReportRow, ...]:
    """Project the review rows in the printed form's sequence, each worded for a person."""
    projected: list[tuple[tuple[int, int], ModeloCalculationReportRow]] = []
    for index, row in enumerate(review_casillas):
        fixed = form.design_values.get(row.casilla_id)
        state = CalculationReportValueState.VALUE if fixed is not None else _row_value_state(row)
        value: ModeloScalar = (
            fixed if fixed is not None else (row.value if state is CalculationReportValueState.VALUE else None)
        )
        placement = form.placements.get(row.casilla_id)
        order = (0, placement.position) if placement is not None else (1, index)
        projected.append(
            (
                order,
                ModeloCalculationReportRow(
                    casilla_id=row.casilla_id,
                    number=row.number,
                    printed_number=form.printed_numbers.get(row.casilla_id),
                    section_path=row.section_path,
                    section_heading=form.off_form_heading if placement is None else placement.section_heading,
                    label=form.labels.get(row.casilla_id, row.label),
                    value_text=_value_text(row, state=state, value=value, language=language),
                    fixed_by_design=fixed is not None,
                    semantic_role=row.semantic_role,
                    declared_input_kind=row.declared_input_kind,
                    row_role=calculation_report_row_role(
                        declared_input_kind=row.declared_input_kind,
                        semantic_role=row.semantic_role,
                    ),
                    formula_id=row.formula_id,
                    realised_kind=row.realised_kind,
                    value_state=state,
                    value=value,
                    legal_refs=row.legal_refs,
                    source_refs=row.source_refs,
                    source_provenance=provenance.get(row.casilla_id, ()),
                ),
            )
        )
    return tuple(row for _order, row in sorted(projected, key=lambda item: item[0]))


def calculation_report_rows(
    review_casillas: tuple[ModeloWorkReviewCasilla, ...],
    *,
    form: ReportFormReading,
    language: OutputLanguage,
) -> tuple[ModeloCalculationReportRow, ...]:
    """The report's rows in the printed form's order, without source provenance.

    Every export that lists a return's boxes reads them from here, so each one
    names, orders and words a box as the calculation report does.
    """
    return _report_rows(review_casillas, form=form, provenance={}, language=language)


def build_modelo_calculation_report(
    *,
    revision: CalculationRevision,
    work_unit: WorkUnit,
    form: ReportFormReading,
    review_casillas: tuple[ModeloWorkReviewCasilla, ...],
    taxpayer_tax_id: str,
    taxpayer_name: str,
    verification_report_id: VerificationReportId | None,
    verification_outcome: VerificationCompletenessStatus | None,
    filing_record_id: FilingRecordId | None,
    authority_logical_generation: str,
    software_identity_grade: AeatSoftwareIdentityGrade | None,
    provenance_key: CalculationReportProvenanceKey,
    report_language: OutputLanguage,
    exported_at: datetime,
    sources: ModeloCalculationReportSources,
    credit_resolutions: tuple[CreditResolutionRecord, ...] = (),
) -> ModeloCalculationReport:
    """Assemble the calculation report for one sealed revision.

    Args:
        revision: The sealed :class:`CalculationRevision` being reported. Its persisted source
            traces ground each row.
        work_unit: The revision's parent work unit, which owns the filing
            coordinates the operator addressed.
        form: The revision's form as :func:`~.calculation_report_form.report_form_reading`
            reads it: the printed order, the part headings, the served labels and
            the figures the design fixes.
        review_casillas: The canonical review rows for the revision, already in
            registry order.
        taxpayer_tax_id: The filer's own tax identifier, shown in full.
        taxpayer_name: The filer's own name, shown in full.
        verification_report_id: Id of the verification run that decided the
            revision, or ``None`` when none did.
        verification_outcome: That run's completeness verdict, or ``None``.
        filing_record_id: Id of the filing record for this revision, or ``None``
            when the revision was never filed.
        authority_logical_generation: Logical generation of the published
            authority the caller's operation is pinned to.
        software_identity_grade: Grade of the identity the filing file for this
            modelo would stamp, or ``None`` when its layout stamps none.
        provenance_key: The profile's derived key every source reference is
            digested with.
        report_language: Language every worded fact of the report is written in,
            and a fact the digest covers.
        exported_at: UTC instant the report was produced.
        sources: The movements and invoices the revision rests on, worded.
        credit_resolutions: The active acceptances that cover a disagreement the
            revision persisted; the report lists them as of its production.

    Returns:
        :class:`ModeloCalculationReport`: The header facts and the casilla rows.
    """
    rows = _report_rows(
        review_casillas,
        form=form,
        provenance=_source_provenance_by_casilla(revision, provenance_key=provenance_key),
        language=report_language,
    )
    ledger_snapshot = revision.ledger_filing_snapshot
    return ModeloCalculationReport(
        header=ModeloCalculationReportHeader(
            modelo=work_unit.modelo,
            filing_year=work_unit.filing_year,
            period=work_unit.period,
            taxpayer_tax_id=taxpayer_tax_id,
            taxpayer_name=taxpayer_name,
            calculation_revision_id=revision.calculation_revision_id,
            calculation_revision_state=revision.state,
            work_unit_id=work_unit.work_unit_id,
            verification_report_id=verification_report_id,
            verification_outcome=verification_outcome,
            filing_record_id=filing_record_id,
            registry_snapshot_ref=revision.registry_snapshot_ref,
            authority_logical_generation=authority_logical_generation,
            ledger_filing_snapshot_fingerprint=(
                None if ledger_snapshot is None else ledger_snapshot.snapshot_fingerprint
            ),
            software_identity_grade=software_identity_grade,
            report_language=report_language,
            exported_at=exported_at,
            row_count=len(rows),
            local_calculation_notice=local_calculation_report_notice(report_language),
            sources=sources,
        ),
        rows=rows,
        credit_resolutions=tuple(
            _report_resolution(record, rows, language=report_language) for record in credit_resolutions
        ),
        entered_casilla_ids=entered_casilla_ids(revision, rows),
    )


def entered_casilla_ids(
    revision: CalculationRevision, rows: tuple[ModeloCalculationReportRow, ...]
) -> tuple[CasillaId, ...]:
    """The reported boxes the filer typed a figure for, in report order; a blank entry states nothing.

    The :class:`CalculationRevision`'s replay inputs also hold every figure a source fed a box,
    such as an invoice's base, and the zeros the calculation was given for
    boxes nobody filled. Only the operator layer records what the filer typed.
    A calculation saved without that layer cannot say; of its replay inputs,
    a box the registry feeds from a source was never typed by hand, and a zero
    there is as likely the calculation's own fill as a figure anyone gave.
    """
    layer = revision.operator_layer
    if layer is not None:
        typed = {**layer.decimal_casilla_inputs, **layer.text_casilla_inputs}
        entered = {casilla_id for casilla_id, value in typed.items() if value.strip()}
        return tuple(row.casilla_id for row in rows if row.casilla_id in entered)
    entered = {casilla_id for casilla_id, value in revision.input_values_by_casilla_id.items() if value.strip()}
    return tuple(
        row.casilla_id
        for row in rows
        if row.casilla_id in entered and row.declared_input_kind is not InputKind.BOUND and not holds_zero(row.value)
    )


def _report_resolution(
    record: CreditResolutionRecord,
    rows: tuple[ModeloCalculationReportRow, ...],
    *,
    language: OutputLanguage,
) -> ModeloCalculationReportResolution:
    fact = record.disagreement
    row = next((row for row in rows if fact.key in (row.casilla_id, row.number)), None)
    accepted = next(source for source in fact.sources if source.role is record.accepted_role)
    return ModeloCalculationReportResolution(
        finding_id=record.finding_key[:SOURCE_DISAGREEMENT_FINDING_ID_LENGTH],
        box=fact.key,
        sources=tuple(
            ModeloCalculationReportResolutionSource(
                role=source.role.value,
                source_family=source.source_family,
                value=disagreement_value_text(source.value),
            )
            for source in fact.sources
        ),
        accepted_role=record.accepted_role.value,
        reason=record.reason,
        resolved_at=record.resolved_at,
        subject=_resolution_subject(row, language),
        accepted_text=value_words(accepted.value, language),
        sources_text=sources_words(fact.sources, language),
    )


def _resolution_subject(row: ModeloCalculationReportRow | None, language: OutputLanguage) -> str:
    """The box a resolution settled, by its printed number and label; a working figure by its label alone."""
    if row is None or (row.printed_number is None and not row.label):
        return report_catalogue_text(RESOLUTION_OTHER_LOCALE_KEY, language)
    if row.printed_number is None:
        return row.label
    return report_catalogue_text(RESOLUTION_LABEL_LOCALE_KEY, language).format(
        number=row.printed_number, label=row.label
    )


__all__ = [
    "CALCULATION_REPORT_CONTENT_VERSION",
    "CALCULATION_REPORT_NOTICE_LOCALE_KEY",
    "RESOLUTION_LABEL_LOCALE_KEY",
    "RESOLUTION_OTHER_LOCALE_KEY",
    "SECTION_OFF_FORM_LOCALE_KEY",
    "SECTION_UNNAMED_LOCALE_KEY",
    "VALUE_NOT_APPLICABLE_LOCALE_KEY",
    "CalculationReportNoticeUnavailableError",
    "CalculationReportRowRole",
    "CalculationReportValueState",
    "CalculationSummaryChromeUnavailableError",
    "ModeloCalculationReport",
    "ModeloCalculationReportHeader",
    "ModeloCalculationReportResolution",
    "ModeloCalculationReportResolutionSource",
    "ModeloCalculationReportRow",
    "ModeloCalculationReportSourceLine",
    "ModeloCalculationReportSourceProvenance",
    "ModeloCalculationReportSources",
    "build_modelo_calculation_report",
    "calculation_report_row_role",
    "calculation_report_rows",
    "casilla_value_words",
    "entered_casilla_ids",
    "local_calculation_report_notice",
    "report_catalogue_text",
]
