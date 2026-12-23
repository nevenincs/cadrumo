"""Bounded aggregate summaries and proof of their settled terminal receipts."""

from __future__ import annotations

import re
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, PositiveInt, model_validator

from ...core.aggregation import BindingSourceKind
from ...core.authority_grade import RegistryAuthorityGrade
from ...core.hashing import canonical_json_bytes
from ...core.hex import Hex64Str
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistrySnapshotError
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority, validate_governed_model
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ..aggregation.received_invoice_withholding import ReceivedInvoiceWithholdingFindingKind
from ..aggregation.service import (
    PerModeloAggregationContributor,
)
from ..aggregation.withholding_modelo_routing import periodic_withholding_modelos
from ..aggregation.withholding_observation_service import (
    WithholdingGenerationAudit,
    WithholdingMutationMode,
    WithholdingWindowBaseline,
)
from ..operations.models import (
    OperationTerminalReceipt,
    require_succeeded_terminal_receipt,
    terminal_receipt_matches,
)
from ..operations.public_period import PublicPeriod
from ..operations.public_scalar import PublicDecimal
from .aggregate_contracts import (
    AGGREGATE_MAX_CLAVE_ROWS,
    AGGREGATE_MAX_RESULT_BYTES,
    AGGREGATE_SAFE_REFUSAL_REASON,
    MODELO_AGGREGATE_OPERATION_DEFINITION_ID,
    MODELO_AGGREGATE_REFUSAL_CODES,
    UNSUPPORTED_MODELO_REFUSAL_REASON,
)
from .aggregate_public import PublicModeloAggregateCommand


class ModeloAggregateWindowBaseline(BaseModel):
    """Metadata-only generation coordinates for one active withholding window."""

    model_config = STRICT_FROZEN_CONFIG

    scope_token: str = Field(min_length=1, max_length=256)
    generation_id: Hex64Str


class ModeloAggregateGenerationAudit(BaseModel):
    """Bounded lineage metadata without withholding evidence rows."""

    model_config = STRICT_FROZEN_CONFIG

    parent_generation_id: Hex64Str
    mode: WithholdingMutationMode
    supersedes_generation_id: str | None = Field(default=None, min_length=64, max_length=64)


class ModeloAggregateWindow(BaseModel):
    """CLI-compatible metadata-only readback of one withholding window."""

    model_config = STRICT_FROZEN_CONFIG

    baseline: ModeloAggregateWindowBaseline
    generation: NonNegativeInt
    generation_audit: ModeloAggregateGenerationAudit | None = None


class ModeloAggregateClaveTotals(BaseModel):
    """One clave's reconciliation totals; perceptor identities never leave custody."""

    model_config = STRICT_FROZEN_CONFIG

    clave: str = Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9]+$")
    percepcion_count: NonNegativeInt
    percibido_total: PublicDecimal
    retencion_total: PublicDecimal


class ModeloAggregateInvoiceFindingCount(BaseModel):
    """How many received invoices state a retención the window leaves out, whole or in part, for one reason.

    The invoices themselves stay in custody; the calculation names each one.
    """

    model_config = STRICT_FROZEN_CONFIG

    kind: ReceivedInvoiceWithholdingFindingKind
    invoice_count: PositiveInt


class ModeloAggregateProjection(BaseModel):
    """Allowlisted aggregation summary; raw observation rows never leave custody.

    ``absent_source_families`` names each stored source an annual summary's
    calculation reads that holds no row, so an empty summary reads as missing
    data rather than as a proven zero. ``calculation_revision_id`` identifies the
    revision whose calculation rows were read and is present whenever any are.
    ``received_invoice_findings`` counts, by reason, the received invoices whose
    stated retención holds a periodic window's calculation back, or is declared
    only in part because the invoice is partly paid, as the calculation finds them.
    ``answered_by_operation`` names the operation that works out the figures of a
    modelo this one does not aggregate, such as an IVA declaration, whose sources
    only its calculation reads; it is absent for a modelo no operation calculates.
    """

    model_config = STRICT_FROZEN_CONFIG

    outcome: Literal["aggregated", "refused"]
    profile_id: UUID
    modelo: str = Field(min_length=1, max_length=16)
    period: PublicPeriod
    provider: PerModeloAggregationContributor | None = None
    observation_count: NonNegativeInt | None = None
    source_kinds: tuple[BindingSourceKind, ...] | None = None
    result_row_count: NonNegativeInt | None = None
    clave_breakdown: tuple[ModeloAggregateClaveTotals, ...] | None = Field(
        default=None, max_length=AGGREGATE_MAX_CLAVE_ROWS
    )
    absent_source_families: tuple[BindingSourceKind, ...] | None = None
    calculation_revision_id: str | None = Field(default=None, min_length=1, max_length=128)
    withholding_window: ModeloAggregateWindow | None = None
    received_invoice_findings: tuple[ModeloAggregateInvoiceFindingCount, ...] = Field(
        default=(), max_length=len(ReceivedInvoiceWithholdingFindingKind)
    )
    refusal_reason: AGGREGATE_SAFE_REFUSAL_REASON | None = None
    answered_by_operation: Literal["modelo.work.calculate"] | None = None

    @model_validator(mode="after")
    def _outcome_shape(self) -> Self:
        if self.answered_by_operation is not None and self.refusal_reason != UNSUPPORTED_MODELO_REFUSAL_REASON:
            raise ValueError("only a refused modelo names the operation that answers it")
        aggregate_fields = (
            self.provider,
            self.observation_count,
            self.source_kinds,
            self.result_row_count,
            self.clave_breakdown,
            self.absent_source_families,
        )
        if self.outcome == "aggregated":
            _require_aggregated_summary_fields(self, aggregate_fields)
            _require_aggregate_row_metadata(self)
        elif self.refusal_reason is None or any(value is not None for value in aggregate_fields):
            raise ValueError("refused result requires only a bounded refusal reason")
        elif (
            self.withholding_window is not None
            or self.calculation_revision_id is not None
            or self.received_invoice_findings
        ):
            raise ValueError("refused result cannot carry a withholding window, calculation rows or findings")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate that exactly a periodic withholding aggregate carries a window, and no annual detail."""
        selected = require_explicit_authority(authority, subject="ModeloAggregateProjection")
        if self.outcome != "aggregated":
            return self
        periodic_modelos = periodic_withholding_modelos(authority=selected)
        if self.modelo in periodic_modelos and self.withholding_window is None:
            raise ValueError("withholding aggregate requires its exact window readback")
        if self.modelo not in periodic_modelos and self.withholding_window is not None:
            raise ValueError("only a periodic withholding aggregate carries a withholding window")
        has_rows = bool(self.clave_breakdown) or bool(self.absent_source_families)
        if self.modelo in periodic_modelos and (has_rows or self.calculation_revision_id is not None):
            raise ValueError("periodic withholding aggregate cannot carry annual detail metadata")
        return self


class ModeloAggregateReport(BaseModel):
    """Private result operand correlated with the settled operation receipt."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    projection: ModeloAggregateProjection
    local_write_performed: bool
    refusal_code: str | None = None


def project_aggregate_window(
    *,
    baseline: WithholdingWindowBaseline,
    generation: int,
    audit: WithholdingGenerationAudit | None,
) -> ModeloAggregateWindow:
    """Project only lineage coordinates from one exact stored withholding window."""
    return ModeloAggregateWindow(
        baseline=ModeloAggregateWindowBaseline(
            scope_token=baseline.scope_token,
            generation_id=baseline.generation_id,
        ),
        generation=generation,
        generation_audit=(
            None
            if audit is None
            else ModeloAggregateGenerationAudit(
                parent_generation_id=audit.parent_generation_id,
                mode=audit.mode,
                supersedes_generation_id=audit.supersedes_generation_id,
            )
        ),
    )


def bounded_aggregate_refusal_reason(error: Exception) -> str:
    """Select a stable reason token without copying exception prose or private facts."""
    candidate: object = getattr(error, "refusal_code", None)
    if candidate is None:
        refusal = getattr(error, "refusal", None)
        candidate = getattr(refusal, "value", refusal)
    if not isinstance(candidate, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,95}", candidate) is None:
        return "invalid_aggregate_input"
    return candidate


def _calculating_operation(
    command: PublicModeloAggregateCommand, *, authority: PinnedAuthorityOperation
) -> Literal["modelo.work.calculate"] | None:
    """Name the calculation when the registry holds an edition of the modelo that computes amounts."""
    if command.modelo not in authority.modelo_ids():
        return None
    try:
        grade = authority.reachable_authority_grade(
            command.modelo, filing_year=command.period.filing_year, period=command.period.code
        )
    except RegistrySnapshotError:
        return None
    return None if grade is RegistryAuthorityGrade.APPLICABILITY else "modelo.work.calculate"


def project_refused_aggregate(
    *,
    profile_id: UUID,
    command: PublicModeloAggregateCommand,
    reason: str,
    authority: PinnedAuthorityOperation,
) -> ModeloAggregateProjection:
    """Build a bounded refusal summary for the original profile and command."""
    answered_by = (
        _calculating_operation(command, authority=authority) if reason == UNSUPPORTED_MODELO_REFUSAL_REASON else None
    )
    return validate_governed_model(
        ModeloAggregateProjection(
            outcome="refused",
            profile_id=profile_id,
            modelo=command.modelo,
            period=command.period,
            refusal_reason=reason,
            answered_by_operation=answered_by,
        ),
        authority=authority,
    )


def project_modelo_aggregate_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release only the bounded summary whose identity and effect match its receipt."""
    if type(result) is not ModeloAggregateReport:
        raise ValueError("invalid modelo-aggregate operation result")
    report = ModeloAggregateReport.model_validate(result.model_dump(mode="python"), strict=True)
    projection = report.projection
    _require_aggregate_receipt_identity(projection, receipt)
    if projection.outcome == "refused":
        _require_refused_aggregate_receipt(report, receipt)
    else:
        _require_successful_aggregate_receipt(report, receipt)
    if len(canonical_json_bytes(projection.model_dump(mode="json"))) > AGGREGATE_MAX_RESULT_BYTES:
        raise ValueError("modelo-aggregate projection exceeds its public result limit")
    return projection


def _require_aggregated_summary_fields(self: ModeloAggregateProjection, aggregate_fields: tuple[object, ...]) -> None:
    """Require complete summary fields and the exact periodic withholding window."""
    if self.refusal_reason is not None or any(value is None for value in aggregate_fields):
        raise ValueError("aggregated result requires the canonical summary fields")
    if self.received_invoice_findings and self.withholding_window is None and self.calculation_revision_id is None:
        raise ValueError("received invoice findings belong to a periodic window or an annual summary's calculation")
    if len({finding.kind for finding in self.received_invoice_findings}) != len(self.received_invoice_findings):
        raise ValueError("received invoice findings are counted once per reason")


def _require_aggregate_row_metadata(self: ModeloAggregateProjection) -> None:
    """Require annual source revisions when calculation rows are present."""
    has_rows = bool(self.clave_breakdown) or bool(self.absent_source_families)
    if has_rows and self.calculation_revision_id is None:
        raise ValueError("calculation rows require the revision they were read for")


def _require_aggregate_receipt_identity(
    projection: ModeloAggregateProjection, receipt: OperationTerminalReceipt
) -> None:
    """Require one exact operation and profile with no failure diagnostics."""
    if (
        receipt.identity.definition_id != MODELO_AGGREGATE_OPERATION_DEFINITION_ID
        or receipt.identity.subject_ref != profile_operation_subject(str(projection.profile_id))
        or receipt.failure_error_code is not None
        or receipt.diagnostic_ref is not None
    ):
        raise ValueError("modelo-aggregate result differs from its terminal receipt")


def _require_refused_aggregate_receipt(report: ModeloAggregateReport, receipt: OperationTerminalReceipt) -> None:
    """Release a refusal only when no write, result or success effect is claimed."""
    if (
        report.local_write_performed
        or not terminal_receipt_matches(
            receipt,
            definition_id=MODELO_AGGREGATE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(report.projection.profile_id)),
            condition=OperationTerminalCondition.REFUSED,
            effect=OperationEffect.NONE,
        )
        or report.refusal_code not in MODELO_AGGREGATE_REFUSAL_CODES
        or receipt.refusal_ref != report.refusal_code
        or receipt.refusal_detail_ref is None
        or receipt.result_ref is not None
    ):
        raise ValueError("modelo-aggregate refusal contradicts its terminal receipt")


def _require_successful_aggregate_receipt(report: ModeloAggregateReport, receipt: OperationTerminalReceipt) -> None:
    """Require the result reference and exact settled write or read-only effect."""
    message = "modelo-aggregate result contradicts its terminal receipt"
    if report.refusal_code is not None:
        raise ValueError(message)
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=MODELO_AGGREGATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(report.projection.profile_id)),
        effect=OperationEffect.UPDATED if report.local_write_performed else OperationEffect.NONE,
        message=message,
    )
