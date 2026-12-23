"""Exact input evidence, caller intent and published result contracts for modelo calculation."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, model_validator

from ...core.external_constants import OutputLanguage
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from .calculation_advisory_projection import ModeloCalculationAdvisories
from .calculation_projection import ModeloCalculationSnapshot
from .calculation_request_fields import ModeloCalculationInputFieldsV1
from .edit_apply_row_contracts import ModeloDetailRowWireV1
from .m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from .metadata_projection import ModeloWorkMetadataSnapshot
from .projection_operation import (
    ProjectUnresolvedBindingProjection,
    ProjectUnresolvedCasillaProjection,
    require_unresolved_boxes_carry_no_value,
)
from .work_change_contracts import ModeloWorkUnitSubjectId


class ModeloWorkCalculateCallerContext(StrEnum):
    """Where one calculation's caller-supplied inputs come from."""

    #: Replay the current head's caller context: the operator's own values,
    #: overrides and clears, detail rows, Modelo 303 filing evidence, Modelo 210
    #: selections and borrador snapshot. Recalculating keeps the operator's work.
    REPLAY_HEAD = "replay_head"
    #: Use exactly the inputs and detail rows this request carries, and nothing
    #: else: the full-specification semantics of ``modelo work calculate``.
    EXPLICIT = "explicit"


class ModeloWorkCalculateRequest(BaseModel):
    """Calculate the current ledger-backed revision for one work unit.

    The optional M303 branch remains absent for other modelos.  Its two filing
    facts are sensitive operator declarations, so the registered operation
    stores this complete request through the secure-reference boundary.

    ``caller_context`` defaults to replaying the head, so a recalculation that
    names no inputs never discards what the operator entered. A request that
    carries inputs or detail rows must say it is explicit; mixing the two is
    refused rather than silently resolved.

    ``actor`` is recorded as sent for a person's session. An automation's session is
    recorded under its own session label, whatever the request carries.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    work_unit_id: ModeloWorkUnitSubjectId
    actor: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]
    ordinary_m303_filing_evidence: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None = None
    caller_context: ModeloWorkCalculateCallerContext = ModeloWorkCalculateCallerContext.REPLAY_HEAD
    inputs: ModeloCalculationInputFieldsV1 = ModeloCalculationInputFieldsV1()
    detail_rows: tuple[ModeloDetailRowWireV1, ...] = Field(default=(), max_length=20_000)

    @model_validator(mode="after")
    def _replay_carries_no_inputs(self) -> Self:
        if self.caller_context is ModeloWorkCalculateCallerContext.REPLAY_HEAD and (
            self.inputs != ModeloCalculationInputFieldsV1() or self.detail_rows
        ):
            raise ValueError("a replaying calculation carries no explicit inputs; mark the request explicit")
        return self


class ModeloOperatorEntriesCarry(StrEnum):
    """What a calculation did with the entries the person made in the head it replaced."""

    #: The earlier head recorded the person's own entries and this calculation
    #: replayed them, so the new head holds them too.
    REPLAYED = "replayed"
    #: The earlier head did not record which of its values the person entered,
    #: so none was replayed: a value no source supplies is absent from the new
    #: head, and one a source supplies now reads as the source gives it.
    NOT_RECORDED = "not_recorded"
    #: The request carried its own inputs. They stand in the new head in place
    #: of whatever the person had entered in the earlier one.
    REPLACED_BY_REQUEST = "replaced_by_request"


class ModeloHeadStatementKind(StrEnum):
    """What kind of caller-supplied statement a calculation head recorded."""

    #: A value the person typed into a box.
    CASILLA_VALUE = "casilla_value"
    #: A value the person set for an input over what its source supplies.
    BINDING_OVERRIDE = "binding_override"
    #: The person's statement that an earlier-filing carry holds no amount.
    ABSENCE_ATTESTATION = "absence_attestation"
    #: The person's stated figure for an earlier filing the product does not hold.
    VALUE_ATTESTATION = "value_attestation"
    #: The person's statement of the carry on one row of a repeating group.
    ROW_ATTESTATION = "row_attestation"
    #: Figures the person entered by hand for an income family the product does not calculate.
    INCOME_FAMILY_ENTRY = "income_family_entry"
    #: A box the person explicitly cleared.
    CLEARED_CASILLA = "cleared_casilla"
    #: The detail rows the head was calculated with.
    DETAIL_ROWS = "detail_rows"
    #: The Modelo 303 filing facts the person answered.
    M303_FILING_EVIDENCE = "m303_filing_evidence"
    #: The Modelo 210 income selections.
    M210_SELECTION = "m210_selection"
    #: The admitted borrador snapshot the head was calculated with.
    BORRADOR_SNAPSHOT = "borrador_snapshot"


class ModeloUnusedHeadStatement(BaseModel):
    """One statement the replaced head recorded that the new calculation did not carry.

    ``subject`` names what the statement speaks of: the casilla id, the binding
    id, the income family token or the borrador snapshot id, and ``None`` for a
    statement about the whole declaration. ``box`` and ``label`` are the printed
    number and the label of the box the statement reaches, when it reaches one
    the form prints. ``value`` is the value the statement held, when it holds
    one. ``words`` says what the statement was, in the result's ``words_language``.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: ModeloHeadStatementKind
    subject: Annotated[str, Field(min_length=1, max_length=256)] | None
    row_identity: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    box: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    label: Annotated[str, Field(min_length=1, max_length=1_024)] | None = None
    value: Annotated[str, Field(min_length=1, max_length=4_096)] | None = None
    words: Annotated[str, Field(min_length=1, max_length=1_024)]


class ModeloWorkCalculateReplacedHead(BaseModel):
    """The calculation head one calculation replaced as the declaration's current one.

    Calculating stores a new revision and removes none. The earlier revision,
    with every value it held, stays readable by its id; ``operator_entries``
    says whether the person's entries in it reached the new head.

    When the request carried its own inputs, ``unused_statements`` names every
    statement the earlier head recorded that the new calculation did not carry.
    ``unused_statements_complete`` is ``False`` when the earlier head did not
    record which of its values the person entered: the list then names only
    the statements it did record, and values the person typed may be missing
    from it. Both keep their defaults for any other carry.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    calculation_revision_id: Annotated[str, Field(min_length=1, max_length=128)]
    operator_entries: ModeloOperatorEntriesCarry
    unused_statements: tuple[ModeloUnusedHeadStatement, ...] = ()
    unused_statements_complete: bool = True

    @model_validator(mode="after")
    def _statements_only_when_replaced(self) -> Self:
        if self.operator_entries is not ModeloOperatorEntriesCarry.REPLACED_BY_REQUEST and (
            self.unused_statements or not self.unused_statements_complete
        ):
            raise ValueError("only a calculation that replaced the person's entries names unused statements")
        return self


class ModeloWorkCalculateMissingResult(BaseModel):
    """Why a saved calculation is not ready: the box that holds the declaration's result has no value.

    ``casilla_ids`` are the result boxes left empty, and ``awaited_binding_ids``
    the entries of ``unresolved_bindings`` they read, directly or through other
    empty boxes; it is empty when no source input is what holds them back.
    ``words`` says both in the result's ``words_language``.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    casilla_ids: Annotated[tuple[Annotated[str, Field(min_length=1, max_length=256)], ...], Field(min_length=1)]
    awaited_binding_ids: tuple[Annotated[str, Field(min_length=1, max_length=256)], ...]
    words: Annotated[str, Field(min_length=1, max_length=4_096)]


class ModeloWorkCalculatePublicResultV3(BaseModel):
    """Writer-returned calculation facts and advisories under the same authority.

    A box in ``unresolved_casillas`` or bound by a binding in
    ``unresolved_bindings`` has no value in ``calculation``. Both lists, and the
    words in them, are the Modelo 100 projection's, in ``words_language``; they
    describe this run and are not stored with the revision. ``missing_result``
    is set when what they leave empty includes the declaration's result: the
    calculation is saved as a draft and is not ready.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[3] = 3
    work_unit_id: ModeloWorkUnitSubjectId
    calculation_revision_id: Annotated[str, Field(min_length=1, max_length=128)]
    calculation: ModeloCalculationSnapshot
    advisories: ModeloCalculationAdvisories
    unit: ModeloWorkMetadataSnapshot
    revision_published: bool
    unresolved_bindings: tuple[ProjectUnresolvedBindingProjection, ...]
    unresolved_casillas: tuple[ProjectUnresolvedCasillaProjection, ...]
    words_language: OutputLanguage
    #: ``None`` when the work unit had no calculation before this one, or when
    #: this one left the same revision current.
    replaced_head: ModeloWorkCalculateReplacedHead | None = None
    #: ``None`` when the calculation gives a result, zero included, or the modelo declares none.
    missing_result: ModeloWorkCalculateMissingResult | None = None

    @model_validator(mode="after")
    def _same_publication(self) -> Self:
        if (
            self.replaced_head is not None
            and self.replaced_head.calculation_revision_id == self.calculation_revision_id
        ):
            raise ValueError("a calculation does not replace the revision it returns")
        self._require_parent_coordinates()
        require_unresolved_boxes_carry_no_value(
            {row.key for row in self.calculation.casilla_values},
            self.unresolved_bindings,
            self.unresolved_casillas,
        )
        if self.missing_result is not None:
            self._require_missing_result_unresolved(self.missing_result)
        return self

    def _require_missing_result_unresolved(self, missing: ModeloWorkCalculateMissingResult) -> None:
        empty = {row.casilla_id for row in (*self.unresolved_casillas, *self.unresolved_bindings)}
        if not empty.issuperset(missing.casilla_ids) or not {
            row.binding_id for row in self.unresolved_bindings
        }.issuperset(missing.awaited_binding_ids):
            raise ValueError("a missing result names a box or an input the calculation did not leave unresolved")

    def _require_parent_coordinates(self) -> None:
        if (
            self.work_unit_id != self.calculation.work_unit_id
            or self.work_unit_id != self.unit.work_unit_id
            or self.calculation_revision_id != self.calculation.calculation_revision_id
            or self.calculation.bucket_id != self.unit.bucket_id
            or self.calculation.modelo != self.unit.modelo
            or self.calculation.filing_year != self.unit.filing_year
            or self.calculation.period != self.unit.period
            or self.calculation.registry_snapshot_ref.revision_id != self.unit.revision_id
        ):
            raise ValueError("calculation result does not match its writer-returned parent")
