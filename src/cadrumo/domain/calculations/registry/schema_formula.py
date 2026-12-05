"""Formula and parameter schema models for the registry."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import Annotated

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from ....core.casilla_id import CasillaId
from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.filing_year import FourDigitYear
from ....core.frozen_mapping import FROZEN_MAPPING
from ....core.identity.digest import ContentDigest
from ....core.period import Period, RegistrySelectorPeriodCode
from ....core.type_adapters import OBJECT_TUPLE_ADAPTER, STRICT_STR_KEYED_MAPPING_ADAPTER
from .errors import RegistryValidationError
from .formula_operator_contracts import require_formula_operator_arity
from .ids import BindingId, FormulaId, ModeloId, ParameterId, RevisionId
from .period_selector_match import registry_period_for_request
from .schema_base import (
    DateAxisField,
    FormulaOperator,
    LegalRefs,
    RegistryModel,
    SourceCitation,
    SourceRefs,
    ThresholdComparison,
    ThresholdComparisonField,
    coerce_enum_member,
)
from .schema_references import LegalReference, SourceReference, governed_period_span
from .schema_scalars import DecimalValue

__all__ = [
    "BracketEntry",
    "BracketKind",
    "DatedValue",
    "FormulaExpression",
    "KeyedBracketEntry",
    "ParameterDefinition",
    "bracket_kind_is_default",
]


class ProjectedCalculationEvidence(RegistryModel):
    """Pinned official provision and source for a compiled calculation change."""

    legal: LegalReference
    source: SourceReference
    amending_document_id: str
    required_text: tuple[str, ...] = Field(min_length=1)

    def covers(self, period: Period) -> bool:
        """Check the entire tax period against both bounded evidence windows."""
        selector = self.source.period_selector
        if selector is not None and (
            not selector.includes_year(period.filing_year)
            or registry_period_for_request(selector.periods_for_year(period.filing_year), period.registry_token) is None
        ):
            return False
        if not period.has_date_span():
            return False
        start, end = period.start_date, period.end_date
        legal_from, legal_to = governed_period_span(self.legal)
        source_from, source_to = self.source.applies_from, self.source.applies_to
        return (
            legal_to is not None
            and legal_from <= start <= end <= legal_to
            and source_from is not None
            and source_to is not None
            and source_from <= start <= end <= source_to
        )


class ProjectedCalculationDelta(RegistryModel):
    """A bounded formula replacement and its calculation-only evidence input."""

    id: str
    modelo_id: ModeloId
    base_revision_id: RevisionId
    first_tax_year: FourDigitYear
    last_tax_year: FourDigitYear
    period: RegistrySelectorPeriodCode
    formula_id: FormulaId
    target_casilla_id: CasillaId
    base_formula_digest: ContentDigest
    expression: FormulaExpression
    evidence_casilla_id: CasillaId
    evidence_binding_id: BindingId
    evidence_label_key: str = Field(min_length=1)
    evidence: tuple[ProjectedCalculationEvidence, ...] = Field(min_length=1)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_span(self) -> ProjectedCalculationDelta:
        if self.last_tax_year < self.first_tax_year:
            raise RegistryValidationError("projected calculation delta has an inverted tax-year span")
        return self


_DISPATCH_TABLE_ENTRIES_ADAPTER: TypeAdapter[list[object] | tuple[object, ...]] = TypeAdapter(
    list[object] | tuple[object, ...], config=ConfigDict(strict=True)
)


def _normalise_dispatch_table_entries(value: object) -> object:
    try:
        mapping = _string_keyed_mapping(value, surface="formula")
    except RegistryValidationError:
        if isinstance(value, Mapping):
            raise
        return value
    if "dispatch_table_entries" not in mapping:
        return mapping
    if "dispatch_table" in mapping:
        raise RegistryValidationError("formula leaf must use dispatch_table or dispatch_table_entries, not both")

    normalised = dict(mapping)
    normalised.pop("dispatch_table_entries")
    normalised["dispatch_table"] = _dispatch_table_from_entries(mapping["dispatch_table_entries"])
    return normalised


def _dispatch_table_from_entries(raw_entries: object) -> dict[str, object]:
    try:
        entries = _DISPATCH_TABLE_ENTRIES_ADAPTER.validate_python(raw_entries)
    except ValidationError as exc:
        raise RegistryValidationError("dispatch_table_entries must be an array") from exc

    dispatch_table: dict[str, object] = {}
    for raw_entry in entries:
        key, parameter = _dispatch_table_entry(raw_entry)
        if key in dispatch_table:
            raise RegistryValidationError(f"dispatch_table_entries duplicate key {key!r}")
        dispatch_table[key] = parameter
    return dispatch_table


def _dispatch_table_entry(raw_entry: object) -> tuple[str, object]:
    try:
        entry = _string_keyed_mapping(raw_entry, surface="dispatch_table_entries entry")
    except RegistryValidationError:
        if isinstance(raw_entry, Mapping):
            raise
        raise RegistryValidationError("dispatch_table_entries entries must be tables") from None
    if set(entry) != {"key", "parameter"}:
        raise RegistryValidationError("dispatch_table_entries entries must declare key and parameter")
    key = entry["key"]
    if not isinstance(key, str):
        raise RegistryValidationError("dispatch_table_entries key must be a string")
    return key, entry["parameter"]


def _string_keyed_mapping(value: object, *, surface: str) -> dict[str, object]:
    try:
        return STRICT_STR_KEYED_MAPPING_ADAPTER.validate_python(value)
    except ValidationError as exc:
        if not isinstance(value, Mapping):
            raise RegistryValidationError(f"{surface} must be a table") from exc
        raise RegistryValidationError(f"{surface} keys must be strings") from exc


class LegalParameterDataType(StrEnum):
    """The shape a legal parameter's declared value takes.

    Overlaps :class:`CasillaDataType` on six tokens but is NOT a narrowing of it: a
    parameter can be a bracket table, and a casilla never can. The two answer different
    questions -- what a stored value IS, and what a parameter DECLARES -- so they are
    kept apart despite the shared spellings.
    """

    DECIMAL = "decimal"
    MONEY = "money"
    INTEGER = "integer"
    RATIO = "ratio"
    TEXT = "text"
    BOOLEAN = "boolean"
    BRACKET_TABLE = "bracket_table"
    KEYED_BRACKET_TABLE = "keyed_bracket_table"


LegalParameterDataTypeField = Annotated[
    LegalParameterDataType, BeforeValidator(coerce_enum_member(LegalParameterDataType))
]
"""Registry token hydrated into a LegalParameterDataType member."""


class BracketKind(StrEnum):
    """How a ``bracket_table`` parameter's rows are read.

    ``PROGRESSIVE`` is the cumulative-cuota schedule (an escala): rates are
    non-negative. ``PHASE_OUT`` is a printed amount that shrinks as the base
    grows (a reduction schedule): rates may be non-positive, and every row's
    value must stay non-negative at both of its bounds.
    """

    PROGRESSIVE = "progressive"
    PHASE_OUT = "phase_out"


BracketKindField = Annotated[BracketKind, BeforeValidator(coerce_enum_member(BracketKind))]
"""Registry token hydrated into a BracketKind member."""


def bracket_kind_is_default(value: object) -> bool:
    """Leave the default bracket kind out of a dump, so revisions saved before the field existed keep their digest."""
    return value is BracketKind.PROGRESSIVE


class FormulaExpression(RegistryModel):
    """Represent one formula leaf or operator node.

    A leaf carries exactly one source, while an operator carries no leaf
    source and must satisfy the canonical argument-count contract.
    """

    op: FormulaOperator | None = None
    args: tuple[FormulaExpression, ...] = ()
    casilla_id: CasillaId | None = None
    binding: BindingId | None = None
    date_binding: BindingId | None = None
    parameter: ParameterId | None = None
    literal: DecimalValue | None = None
    text_literal: str | None = Field(default=None, min_length=1, max_length=256)
    dispatch_table: Annotated[Mapping[str, ParameterId], FROZEN_MAPPING] | None = None

    @model_validator(mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_dispatch_table_entries(cls, value: object) -> object:
        return _normalise_dispatch_table_entries(value)

    @field_validator("args", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _args_from_json_array(cls, value: object) -> object:
        # The model-level before-validator above hands pydantic a Python
        # mapping, so a JSON array reaches this strict tuple field as a list.
        if isinstance(value, list):
            return OBJECT_TUPLE_ADAPTER.validate_python(value)
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_expression(self) -> FormulaExpression:
        populated_leaves = [
            self.casilla_id is not None,
            self.binding is not None,
            self.date_binding is not None,
            self.parameter is not None,
            self.literal is not None,
            self.text_literal is not None,
            self.dispatch_table is not None,
        ]
        if self.op is None:
            if self.args:
                raise RegistryValidationError("formula leaf must not declare args")
            if sum(populated_leaves) != 1:
                raise RegistryValidationError("formula leaf must declare exactly one source")
            if self.dispatch_table is not None and not self.dispatch_table:
                raise RegistryValidationError("dispatch_table leaf must declare at least one entry")
            return self
        if sum(populated_leaves):
            raise RegistryValidationError("formula operator must not declare leaf sources")
        require_formula_operator_arity(self.op, len(self.args))
        self._validate_operator_operands()
        return self

    def _validate_operator_operands(self) -> None:
        """Require the exact leaf kinds admitted by text and record operators."""
        self._validate_text_operands()
        if self.op in {"record_row_unused", "manual_input_supplied"} and self.args[0].binding is None:
            raise RegistryValidationError(f"{self.op} requires one binding leaf")

    def _validate_text_operands(self) -> None:
        """Restrict text operands to text_equal and unresolved_outcome and require their admitted leaf sources."""
        if self.op == "text_equal":
            self._validate_text_equal_operands()
        elif self.op == "unresolved_outcome":
            self._validate_unresolved_outcome_operands()
        elif any(arg.text_literal is not None for arg in self.args):
            raise RegistryValidationError("text_literal may only be an operand of text_equal or unresolved_outcome")

    def _validate_text_equal_operands(self) -> None:
        if any(arg.binding is None and arg.casilla_id is None and arg.text_literal is None for arg in self.args):
            raise RegistryValidationError("text_equal requires binding, casilla, or text_literal leaves")

    def _validate_unresolved_outcome_operands(self) -> None:
        if self.args[0].text_literal is None:
            raise RegistryValidationError("unresolved_outcome requires one text_literal leaf naming its reason")
        if len(self.args) == 2 and self.args[1].casilla_id is None:
            raise RegistryValidationError("unresolved_outcome names the box the operator states as a casilla leaf")


class DatedValue(RegistryModel):
    """Map one decimal value to a date axis and validity window."""

    value: DecimalValue
    date_axis: DateAxisField
    valid_from: date
    valid_to: date | None = None
    comparison: ThresholdComparisonField = ThresholdComparison.EXCLUSIVE
    """How this value is compared when it is used as a threshold.

    A provision can be redrafted so that only the COMPARISON moves: LIVA art.
    103.Dos.2 read "exceda en un 20 por 100" until 2014 and "exceda en un 10 por
    ciento o mas" from 2015, and the added "o mas" shifts the boundary case from
    excluded to included. Two redactions of one provision therefore differ on the
    operator as well as the value, and could not be two dated values while the
    operator lived in a Python year branch.

    Defaults to EXCLUSIVE, which is the semantics every shipped value is read
    with today, so declaring the field changes no existing meaning. A value that
    is not used as a threshold simply never has it read.
    """

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_window(self) -> DatedValue:
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise RegistryValidationError("dated value valid_to must be on or after valid_from")
        return self


class BracketEntry(RegistryModel):
    """One row of a piecewise-linear bracket schedule (e.g. an IRPF escala).

    Each entry encodes a half-open base-amount interval ``[lower_bound, upper_bound]``
    plus the cuota previously accumulated up to ``lower_bound`` (``fixed_addition``)
    and the marginal rate applied to the slice above ``lower_bound``. The sign
    contract of the rate belongs to the owning parameter's ``bracket_kind``. A ``None``
    ``upper_bound`` declares the open-ended top bracket.

    Cuota for a base amount ``base`` resolved by `lookup_bracket`:
        cuota = fixed_addition + marginal_rate * (base - lower_bound)
    """

    lower_bound: DecimalValue
    upper_bound: DecimalValue | None = None
    fixed_addition: DecimalValue
    marginal_rate: DecimalValue
    valid_from: date
    valid_to: date | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_bracket(self) -> BracketEntry:
        if self.upper_bound is not None and self.upper_bound < self.lower_bound:
            raise RegistryValidationError("bracket upper_bound must be on or after lower_bound")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise RegistryValidationError("bracket valid_to must be on or after valid_from")
        if self.lower_bound < Decimal("0"):
            raise RegistryValidationError("bracket lower_bound must be non-negative")
        return self


class KeyedBracketEntry(RegistryModel):
    """One row of a string-keyed rate-lookup table.

    Sister shape to :class:`BracketEntry` for parameters that dispatch on
    a categorical registry token rather than a piecewise-linear numeric
    interval. Each row binds a ``key`` (e.g. an IRNR ``tipo_renta`` code:
    ``general`` / ``ue_residente`` / ``ganancia_patrimonial`` /
    ``inmobiliaria``) to a ``value`` (typically a Decimal rate) within a
    ``valid_from``/``valid_to`` window. Lookup is exact-match on
    ``(key, year)`` — there is no notion of interval overlap because the
    domain is token-discrete, not numeric-continuous.

    First consumer: M210 IRNR ``m210-tipo-gravamen-2025``.
    """

    key: str = Field(min_length=1, max_length=64)
    value: DecimalValue
    valid_from: date
    valid_to: date | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_keyed_bracket(self) -> KeyedBracketEntry:
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise RegistryValidationError("keyed_bracket valid_to must be on or after valid_from")
        return self


def _brackets_overlap_in_same_window(prev: BracketEntry, current: BracketEntry) -> bool:
    """Return True when two adjacent brackets share a valid_from window and overlap.

    The pre-sorted iteration walks ``(valid_from, lower_bound)``
    order so two brackets only need to be compared when they share
    the ``valid_from`` key. Overlap is defined against a closed-
    open interval: ``prev.upper_bound`` is exclusive, so
    ``current.lower_bound`` reaching strictly below it is the
    violation. A ``prev.upper_bound`` of ``None`` (open-ended)
    short-circuits to "no overlap" — the open right edge is the
    caller's escape hatch.
    """
    if prev.valid_from != current.valid_from:
        return False
    if prev.upper_bound is None:
        return False
    return current.lower_bound < prev.upper_bound


def _brackets_overlap_across_windows(first: BracketEntry, second: BracketEntry) -> bool:
    """Return True when two differently-dated brackets are both live and collide.

    ``_brackets_overlap_in_same_window`` only compares rows sharing a
    ``valid_from``, so two rows declared in different windows could cover the
    same numeric interval on a date both windows contain. ``resolve_bracket``
    gathers every date-valid row, sorts by ``lower_bound`` alone, and returns the
    first base match, so declaration order -- not the registry -- decided the
    fixed addition and the tax result.

    Overlap requires both axes to collide: the validity windows must share at
    least one date, and the numeric intervals must intersect. Rows for
    consecutive filing years reuse the same tranches by design and stay legal
    because their windows are disjoint. ``None`` is unbounded on both axes.
    """
    if first.valid_from == second.valid_from:
        return False
    if first.valid_to is not None and first.valid_to < second.valid_from:
        return False
    if second.valid_to is not None and second.valid_to < first.valid_from:
        return False
    if first.upper_bound is not None and second.lower_bound >= first.upper_bound:
        return False
    return not (second.upper_bound is not None and first.lower_bound >= second.upper_bound)


def _keyed_bracket_windows_overlap(first: KeyedBracketEntry, second: KeyedBracketEntry) -> bool:
    """Return whether two rows for one key are simultaneously applicable.

    Keyed-bracket resolution selects by categorical key and filing year.  Two
    rows with the same key therefore cannot share even one validity date: the
    resolver would find two values and fail only after the registry had loaded.
    """
    if first.key != second.key:
        return False
    if first.valid_to is not None and first.valid_to < second.valid_from:
        return False
    return second.valid_to is None or second.valid_to >= first.valid_from


class NonFilingAxisAdmission(RegistryModel):
    """The declared justification for keying a parameter to a non-filing date.

    Every dated value that ships today uses ``filing_period``, and that is not an
    accident of authoring: for most regulated figures the period a declaration
    covers IS the thing the law keys to. The other axes exist for figures fixed
    by an EVENT -- a capital good's acquisition, an invoice's issue date -- where
    the filing period genuinely cannot express the rule.

    That distinction is a legal claim, so it is declared rather than inferred. A
    parameter reaching for a non-filing axis must name the provision that fixes
    the event date and say why the filing period cannot carry it, and the pair is
    checked at load. Without this an author can silently move a figure onto an
    event axis, which changes WHICH LAW applies to an old fact -- the exact defect
    the single-value tripwires elsewhere in this tree exist to force into the open.

    Attributes:
        date_axis: The axis being admitted. Must equal the axis the parameter's
            values actually carry, so the declaration cannot drift from the data.
        legal_ref: Catalogue id of the provision that fixes the event date.
        reason: Why the filing period cannot express this figure's applicability.
    """

    date_axis: DateAxisField
    legal_ref: str = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=40, max_length=1000)


class ParameterDefinition(RegistryModel):
    """Declare a dated or bracketed parameter with legal/source grounding.

    The data type selects scalar values, numeric brackets, or keyed brackets;
    validation rejects empty, mixed, or overlapping declarations.
    """

    id: ParameterId
    data_type: LegalParameterDataTypeField
    unit: str
    values: tuple[DatedValue, ...] = Field(default_factory=tuple)
    brackets: tuple[BracketEntry, ...] = Field(default_factory=tuple)
    keyed_brackets: tuple[KeyedBracketEntry, ...] = Field(default_factory=tuple)
    bracket_axis: DateAxisField | None = None
    bracket_kind: BracketKindField = Field(default=BracketKind.PROGRESSIVE, exclude_if=bracket_kind_is_default)
    non_filing_axis_admission: NonFilingAxisAdmission | None = None
    legal_refs: LegalRefs
    source_refs: SourceRefs
    source_citations: tuple[SourceCitation, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_bracket_table(self) -> ParameterDefinition:
        if self.bracket_kind is not BracketKind.PROGRESSIVE and self.data_type != "bracket_table":
            raise RegistryValidationError(
                f"parameter {self.id!r} declares bracket_kind {self.bracket_kind.value!r} but is not a bracket_table",
            )
        if self.data_type == "bracket_table":
            self._validate_bracket_table_shape()
        elif self.data_type == "keyed_bracket_table":
            self._validate_keyed_bracket_table_shape()
        else:
            self._validate_non_bracket_table_shape()
        return self

    def _validate_bracket_table_shape(self) -> None:
        """Verify a bracket_table parameter has brackets, no values, an axis, and no overlaps.

        Four contracts:
        * non-empty ``brackets`` tuple
        * no ``values`` (dated scalar map is mutually exclusive)
        * ``bracket_axis`` declared
        * no two brackets sharing the same ``valid_from`` window
          overlap on their ``lower_bound`` / ``upper_bound``
          interval (closed-open)
        """
        if not self.brackets:
            raise RegistryValidationError(f"parameter {self.id!r} declares bracket_table but has no brackets")
        if self.values:
            raise RegistryValidationError(f"parameter {self.id!r} cannot mix bracket_table and dated values")
        if self.keyed_brackets:
            raise RegistryValidationError(f"parameter {self.id!r} cannot mix bracket_table and keyed_brackets")
        if self.bracket_axis is None:
            raise RegistryValidationError(f"parameter {self.id!r} bracket_table requires a bracket_axis")
        for row in self.brackets:
            self._validate_bracket_row_kind(row)
        self._validate_bracket_overlaps()

    def _validate_bracket_overlaps(self) -> None:
        """Verify no two brackets overlap, within one validity window or across overlapping windows."""
        sorted_brackets = sorted(self.brackets, key=lambda b: (b.valid_from, b.lower_bound))
        for prev, current in pairwise(sorted_brackets):
            if _brackets_overlap_in_same_window(prev, current):
                raise RegistryValidationError(
                    f"parameter {self.id!r} brackets {prev.lower_bound}-{prev.upper_bound} "
                    f"and {current.lower_bound}-{current.upper_bound} overlap within the same window",
                )
        for index, first in enumerate(sorted_brackets):
            for second in sorted_brackets[index + 1 :]:
                if _brackets_overlap_across_windows(first, second):
                    raise RegistryValidationError(
                        f"parameter {self.id!r} brackets {first.lower_bound}-{first.upper_bound} "
                        f"(valid from {first.valid_from.isoformat()}) and "
                        f"{second.lower_bound}-{second.upper_bound} "
                        f"(valid from {second.valid_from.isoformat()}) have overlapping validity "
                        f"windows and overlapping bounds, so bracket resolution would depend on "
                        f"declaration order",
                    )

    def _validate_bracket_row_kind(self, row: BracketEntry) -> None:
        """Verify one row obeys the rate and value contract of the table's ``bracket_kind``."""
        span = f"{row.lower_bound}-{row.upper_bound}"
        if self.bracket_kind is BracketKind.PROGRESSIVE:
            if row.marginal_rate < Decimal("0"):
                raise RegistryValidationError(
                    f"parameter {self.id!r} progressive bracket {span} marginal_rate must be non-negative",
                )
            return
        if row.marginal_rate > Decimal("0"):
            raise RegistryValidationError(
                f"parameter {self.id!r} phase_out bracket {span} marginal_rate must be non-positive",
            )
        if row.fixed_addition < Decimal("0"):
            raise RegistryValidationError(
                f"parameter {self.id!r} phase_out bracket {span} fixed_addition must be non-negative",
            )
        if row.upper_bound is None:
            if row.marginal_rate != Decimal("0"):
                raise RegistryValidationError(
                    f"parameter {self.id!r} phase_out open bracket from {row.lower_bound} must have marginal_rate 0",
                )
            return
        value_at_upper = row.fixed_addition + row.marginal_rate * (row.upper_bound - row.lower_bound)
        if value_at_upper < Decimal("0"):
            raise RegistryValidationError(
                f"parameter {self.id!r} phase_out bracket {span} is negative at its upper bound",
            )

    def _validate_keyed_bracket_table_shape(self) -> None:
        """Verify a keyed_bracket_table parameter has a valid keyed shape.

        Five contracts mirror the numeric ``bracket_table`` shape:
        * non-empty ``keyed_brackets`` tuple
        * no ``values`` (dated scalar map is mutually exclusive)
        * no ``brackets`` (numeric-interval table is mutually exclusive)
        * no two ``keyed_brackets`` share the same ``(key, valid_from)``
          pair (exact-match lookup requires a unique row per key per
          window; duplicates would make the lookup non-deterministic)
        * no two rows for one key have overlapping validity windows
        """
        if not self.keyed_brackets:
            raise RegistryValidationError(
                f"parameter {self.id!r} declares keyed_bracket_table but has no keyed_brackets",
            )
        if self.values:
            raise RegistryValidationError(f"parameter {self.id!r} cannot mix keyed_bracket_table and dated values")
        if self.brackets:
            raise RegistryValidationError(f"parameter {self.id!r} cannot mix keyed_bracket_table and numeric brackets")
        seen: set[tuple[str, date]] = set()
        for row in self.keyed_brackets:
            pair = (row.key, row.valid_from)
            if pair in seen:
                raise RegistryValidationError(
                    f"parameter {self.id!r} keyed_brackets contains duplicate (key, valid_from) pair {pair!r}",
                )
            seen.add(pair)
        ordered_rows = sorted(self.keyed_brackets, key=lambda row: (row.key, row.valid_from))
        for index, first in enumerate(ordered_rows):
            for second in ordered_rows[index + 1 :]:
                if _keyed_bracket_windows_overlap(first, second):
                    raise RegistryValidationError(
                        f"parameter {self.id!r} keyed_brackets key {first.key!r} has overlapping validity "
                        f"windows [{first.valid_from.isoformat()}, {first.valid_to}] and "
                        f"[{second.valid_from.isoformat()}, {second.valid_to}], so keyed bracket resolution "
                        "would be ambiguous",
                    )

    def _validate_non_bracket_table_shape(self) -> None:
        """Reject brackets / keyed_brackets / bracket_axis on a non-bracket-table parameter."""
        if not self.values:
            raise RegistryValidationError(f"parameter {self.id!r} has no dated values")
        if self.brackets:
            raise RegistryValidationError(
                f"parameter {self.id!r} declares brackets but data_type is {self.data_type!r}; use 'bracket_table'",
            )
        if self.keyed_brackets:
            raise RegistryValidationError(
                f"parameter {self.id!r} declares keyed_brackets but data_type is {self.data_type!r}; "
                "use 'keyed_bracket_table'",
            )
        if self.bracket_axis is not None:
            raise RegistryValidationError(f"parameter {self.id!r} declares bracket_axis but is not a bracket_table")
