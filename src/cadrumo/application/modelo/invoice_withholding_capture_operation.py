"""Registered exact-profile operation for received-invoice withholding capture."""

from __future__ import annotations

from pydantic import BaseModel

from ..ledger.read_access import resolve_ledger_request_commit_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
    OperationSchemaBindingV1,
)
from ..operations.subject_reference import OperationSubjectReferenceV1
from .invoice_withholding_capture_contracts import (
    MODELO_INVOICE_WITHHOLDING_CAPTURE_OPERATION_DEFINITION_ID,
    MODELO_INVOICE_WITHHOLDING_CAPTURE_PHASES,
    MODELO_INVOICE_WITHHOLDING_CAPTURE_REFUSAL_CODES,
    ModeloInvoiceWithholdingCapturePortsFactory,
    ModeloInvoiceWithholdingCaptureProjection,
    ModeloInvoiceWithholdingCaptureReport,
    ModeloInvoiceWithholdingCaptureRequest,
)
from .invoice_withholding_capture_execution import (
    ModeloInvoiceWithholdingCaptureExecutor,
)
from .invoice_withholding_capture_projection import (
    project_modelo_invoice_withholding_capture_result,
)


def build_modelo_invoice_withholding_capture_definition(
    factory: ModeloInvoiceWithholdingCapturePortsFactory,
) -> OperationDefinition:
    """Declare secure storage, honest effects, and exact-profile mutation custody."""
    return OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_INVOICE_WITHHOLDING_CAPTURE_OPERATION_DEFINITION_ID,
        request_type=ModeloInvoiceWithholdingCaptureRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloInvoiceWithholdingCaptureReport,
        executor_factory=OperationExecutorFactory(
            request_type=ModeloInvoiceWithholdingCaptureRequest,
            executor_type=ModeloInvoiceWithholdingCaptureExecutor,
            build=lambda: ModeloInvoiceWithholdingCaptureExecutor(factory),
        ),
        phase_codes=MODELO_INVOICE_WITHHOLDING_CAPTURE_PHASES,
        interaction_kinds=frozenset(),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
        refusal_detail_codes=MODELO_INVOICE_WITHHOLDING_CAPTURE_REFUSAL_CODES,
    )


def resolve_modelo_invoice_withholding_capture_access(
    request: OperationRequest[BaseModel],
    context: OperationAccessContext,
    /,
) -> ResolvedOperationAccess:
    """Bind exact profile and all-period invoice-catalogue rights, including fresh COMMIT."""
    return resolve_ledger_request_commit_access(
        request,
        context,
        definition_id=MODELO_INVOICE_WITHHOLDING_CAPTURE_OPERATION_DEFINITION_ID,
        request_type=ModeloInvoiceWithholdingCaptureRequest,
    )


def build_modelo_invoice_withholding_capture_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the hidden financial request to its closed safe summary projection."""
    return OperationPublicDefinitionRegistrationV1.compose(
        definition=definition,
        request_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".request",
            schema_version=1,
            model_type=ModeloInvoiceWithholdingCaptureRequest,
        ),
        result_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".result",
            schema_version=2,
            model_type=ModeloInvoiceWithholdingCaptureProjection,
        ),
        result_projector=project_modelo_invoice_withholding_capture_result,
        access_resolver=resolve_modelo_invoice_withholding_capture_access,
    )


__all__ = [
    "build_modelo_invoice_withholding_capture_definition",
    "build_modelo_invoice_withholding_capture_registration",
    "resolve_modelo_invoice_withholding_capture_access",
]
