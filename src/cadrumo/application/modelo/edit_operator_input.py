"""Volatile operator input conversion before amount-free operation admission.

The native input encoding is held only in bounded memory buffers. The worker
validates it into the canonical domain batch once; that model is neither
serialized into an operation request nor hashed as an admission operand.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from pydantic_core import InitErrorDetails

from ...core.errors.hierarchy import CadrumoError
from ...core.external_constants import OutputLanguage
from ...core.hashing import reject_duplicate_json_members, reject_json_constant
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ..operations.financial_operand_contract import (
    OperationFinancialOperandRefusalCode,
    OperationFinancialOperandRefusedError,
)
from .edit_apply_contracts import ModeloEditApplySubmissionV1
from .edit_models import ModeloEditSubmissionV1
from .edit_operation_requests import ModeloEditApplyOperationRequestV2, ModeloEditPreflightRequestV2
from .lifecycle_view_refusal_doors import unit_status_verdict
from .refusal_door_verdicts import caller_defect_verdict, operator_choice_verdict


class ModeloEditOperatorInputV2(BaseModel):
    """Exact bounded human input encoding for all four canonical intent families.

    ``output_language`` is the language the filer reads the edit's check in:
    a preflight says its findings and any refusal in it.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    input_version: Literal[2] = 2
    submission: ModeloEditApplySubmissionV1 = Field(repr=False)
    output_language: OutputLanguage


@dataclass(slots=True)
class PreparedModeloEditOperand:
    """Call-scoped transfer of the safe request and private complete batch."""

    request: ModeloEditApplyOperationRequestV2 | ModeloEditPreflightRequestV2
    operand: ModeloEditSubmissionV1 | None = field(repr=False)

    def release(self) -> None:
        """Drop the intake scope's reference after transfer or refusal."""
        self.operand = None


def prepare_modelo_edit_operand(
    *, definition_id: str, profile_id: UUID, subject_ref: str, input_json: str, authority: GovernedFactSource
) -> PreparedModeloEditOperand:
    """Validate human input before creating any operation, provenance or content digest.

    The safe request is validated against ``authority`` before the transfer
    holding the operand exists, so a refusal leaves no operand to release.
    """
    encoded: ModeloEditOperatorInputV2 | None = None
    operand: ModeloEditSubmissionV1 | None = None
    try:
        if definition_id not in {"modelo.edit.apply", "modelo.edit.preflight"}:
            raise OperationFinancialOperandRefusedError(
                OperationFinancialOperandRefusalCode.WRONG_MODEL,
                precondition_verdict=caller_defect_verdict("financial_operand_definition"),
            )
        # Verify JSON membership and finiteness before Pydantic hydrates input.
        # No re-encoding or content fingerprint is produced from financial values.
        checked = json.loads(
            input_json, object_pairs_hook=reject_duplicate_json_members, parse_constant=reject_json_constant
        )
        del checked
        encoded = ModeloEditOperatorInputV2.model_validate_json(input_json)
        operand = encoded.submission.to_submission()
        if definition_id == "modelo.edit.apply" and (operand.lexemes or operand.held):
            # Entries as typed and held changes are a preflight's to read; an apply takes typed values only.
            raise OperationFinancialOperandRefusedError(
                OperationFinancialOperandRefusalCode.ENTRY_AS_TYPED,
                precondition_verdict=operator_choice_verdict("financial_operand_entry_as_typed"),
            )
        if definition_id == "modelo.edit.preflight" and operand.ordinary_m303_filing_evidence is not None:
            # Filing answers are authored only by the calculation an apply runs; a check writes nothing.
            raise OperationFinancialOperandRefusedError(
                OperationFinancialOperandRefusalCode.WRONG_MODEL,
                precondition_verdict=caller_defect_verdict("financial_operand_filing_answers"),
            )
        baseline = operand.baseline
        if baseline.bucket_id != str(profile_id) or baseline.work_unit_id != subject_ref:
            raise OperationFinancialOperandRefusedError(
                OperationFinancialOperandRefusalCode.WRONG_BASELINE,
                precondition_verdict=unit_status_verdict("financial_operand_baseline", subject_ref),
            )
        request = (
            ModeloEditApplyOperationRequestV2(
                profile_id=profile_id, work_unit_id=baseline.work_unit_id, financial_baseline_ref=baseline.baseline_id
            )
            if definition_id == "modelo.edit.apply"
            else ModeloEditPreflightRequestV2(
                profile_id=profile_id,
                work_unit_id=baseline.work_unit_id,
                financial_baseline_ref=baseline.baseline_id,
                output_language=encoded.output_language,
            )
        )
        try:
            request = validate_governed_model(request, authority=authority)
        except (ValidationError, CadrumoError):
            raise
        except ValueError as refused:
            # A governed validator refuses as a model validator does, so its message reaches the caller.
            detail: InitErrorDetails = {"type": "value_error", "loc": (), "input": None, "ctx": {"error": refused}}
            raise ValidationError.from_exception_data(type(request).__name__, [detail]) from None
        return PreparedModeloEditOperand(request=request, operand=operand)
    finally:
        input_json = ""
        encoded = None
        operand = None
