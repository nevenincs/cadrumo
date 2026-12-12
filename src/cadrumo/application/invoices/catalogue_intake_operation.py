"""Canonical wizard and bulk invoice import under exact-profile worker authority."""

from __future__ import annotations

from datetime import timedelta

from pydantic import BaseModel

from ..ledger.read_access import resolve_ledger_exact_request_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import (
    RECORDED_IDEMPOTENT_SECURE_INPUT_PARTIAL_UPDATE_CAPABILITIES,
    OperationReplayPolicy,
)
from ..operations.execution_actor import OperationExecutionCallerReader
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.secret_submission import OperationEphemeralSecretDeclaration
from ..operations.subject_reference import OperationSubjectReferenceV1
from .catalogue_intake_contracts import (
    INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    INVOICE_IMPORT_STREAM_OPERATION_DEFINITION_ID,
    INVOICE_IMPORT_WORKBOOK_INPUT_KIND,
    INVOICE_INTAKE_PROJECTION_TYPES,
    INVOICE_INTAKE_REQUEST_TYPES,
    INVOICE_WIZARD_OPERATION_DEFINITION_ID,
    InvoiceImportRequest,
    InvoiceImportStreamRequest,
    InvoiceIntakeExecutionResult,
)
from .catalogue_intake_executor import InvoiceIntakeExecutor
from .catalogue_intake_operation_ports import InvoiceIntakePortsFactory
from .catalogue_intake_projection import project_invoice_intake_result
from .catalogue_intake_refusal import (
    INVOICE_WIZARD_VALIDATION_REFUSAL_CODE,
)


def _definition(
    definition_id: str,
    factory: InvoiceIntakePortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    request_type = INVOICE_INTAKE_REQUEST_TYPES[definition_id]
    capabilities = RECORDED_IDEMPOTENT_SECURE_INPUT_PARTIAL_UPDATE_CAPABILITIES
    ephemeral_secret = None
    person_act = OperationPersonAct.NONE
    if definition_id == INVOICE_IMPORT_STREAM_OPERATION_DEFINITION_ID:
        # Metadata alone cannot replay a one-use workbook. The canonical
        # invoice identities still guard each newly admitted apply.
        capabilities = capabilities.model_copy(update={"replay": OperationReplayPolicy.NONE})
        ephemeral_secret = OperationEphemeralSecretDeclaration(
            secret_kind=INVOICE_IMPORT_WORKBOOK_INPUT_KIND, lifetime=timedelta(minutes=1)
        )
        person_act = OperationPersonAct.PERSONS
    return build_single_phase_definition(
        person_act=person_act,
        definition_id=definition_id,
        request_type=request_type,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=InvoiceIntakeExecutionResult,
        executor_type=InvoiceIntakeExecutor,
        build=lambda: InvoiceIntakeExecutor(factory, execution_caller_reader=execution_caller_reader),
        capabilities=capabilities,
        refusal_detail_codes=frozenset({INVOICE_WIZARD_VALIDATION_REFUSAL_CODE})
        if definition_id == INVOICE_WIZARD_OPERATION_DEFINITION_ID
        else frozenset(),
        # A book only the column-naming model reads refuses with the reader
        # verdict; a frontend in another process
        # learns it only from the recorded detail. Its context is the scrubbed
        # envelope context: file names, header names and row numbers, never
        # cell values.
        public_error_detail=definition_id != INVOICE_WIZARD_OPERATION_DEFINITION_ID,
        ephemeral_secret=ephemeral_secret,
    )


def build_invoice_import_definition(factory: InvoiceIntakePortsFactory) -> OperationDefinition:
    """Enroll the existing human invoice-book import."""
    return _definition(
        INVOICE_IMPORT_OPERATION_DEFINITION_ID,
        factory,
    )


def build_invoice_import_stream_definition(factory: InvoiceIntakePortsFactory) -> OperationDefinition:
    """Enroll protected XLSX intake for the authenticated CLI."""
    return _definition(INVOICE_IMPORT_STREAM_OPERATION_DEFINITION_ID, factory)


def build_invoice_wizard_definition(
    factory: InvoiceIntakePortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Enroll the all-fields typed invoice entry without substituting add.

    Every field is stated up front and validated here, so an automation may make the
    entry as a person does. ``execution_caller_reader`` names the frontend and
    session that admitted an execution, so an automation's entry is recorded under
    its session's label.
    """
    return _definition(
        INVOICE_WIZARD_OPERATION_DEFINITION_ID,
        factory,
        execution_caller_reader=execution_caller_reader,
    )


def resolve_invoice_intake_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """The existing catalogue reads require whole-profile rights and actual COMMIT, except a preview's."""
    previews = (
        isinstance(request.payload, (InvoiceImportRequest, InvoiceImportStreamRequest)) and request.payload.preview
    )
    return resolve_ledger_exact_request_access(
        request,
        context,
        request_types=INVOICE_INTAKE_REQUEST_TYPES,
        commit_definition_ids=frozenset(INVOICE_INTAKE_REQUEST_TYPES)
        - ({request.definition_id} if previews else frozenset()),
    )


def build_invoice_intake_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Compile both closed schemas and bind truthful receipt disclosure."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=INVOICE_INTAKE_PROJECTION_TYPES[definition.definition_id],
        result_projector=project_invoice_intake_result,
        access_resolver=resolve_invoice_intake_access,
    )


__all__ = [
    "build_invoice_import_definition",
    "build_invoice_import_stream_definition",
    "build_invoice_intake_registration",
    "build_invoice_wizard_definition",
    "resolve_invoice_intake_access",
]
